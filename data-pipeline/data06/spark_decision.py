"""Spark-managed state for the action classification query."""
import hashlib
import json
from datetime import datetime
from time import perf_counter_ns, time_ns

import event_schema as fields
from pyspark.sql import Row, functions as F
from pyspark.sql.streaming import StatefulProcessor
from pyspark.sql.types import LongType, StringType, StructField, StructType

from refined import action_source, INVALID, decision_group, decision_order, rejection_reason
from recent_actions import session_id_after
from replay_policy import DEFAULT_RETENTION_SECONDS


MINUTE_MS = 60_000
EVENT_OWNER_BUCKETS = 1024


def elapsed_buckets(index, previous_ms, now_ms):
    """Only earlier minutes can expire. Older buckets were drained on the previous advance."""
    start, end = previous_ms // MINUTE_MS, now_ms // MINUTE_MS
    if end <= start:
        return ()
    if end - start <= 3:
        return ((minute,) for minute in range(start, end))
    # Sparse groups may jump hours. Materialize keys before deleting from the map.
    return [k for k in index.keys() if k[0] < end]


class EventOwners(StatefulProcessor):
    """Keep one session-group owner for each valid event ID within its retention window."""

    def __init__(self, retention_ms, inline_metadata=False, run_id=None, live=False):
        self.retention_ms = retention_ms
        self.inline_metadata = inline_metadata
        self.run_id = run_id
        self.live = live

    def init(self, handle):
        self.owners = handle.getMapState('event_owners', 'event_id string',
                                         'owner string, expires_ms long')
        self.expiries = handle.getMapState('owner_expiries', 'minute long', 'ids array<string>')
        self.clock = handle.getValueState('owner_clock', 'clock_ms long')

    def handleInputRows(self, key, rows, timerValues):
        saved = self.clock.get()
        clock = saved[0] if saved else 0
        # A missing clock identifies a new group in this atomic state store.
        # Only its first valid row is guaranteed not to have an existing owner.
        fresh = saved is None
        pending_bucket = None
        pending_ids = []
        for row in sorted(rows, key=lambda item: (item.broker_ms, item.partition, item.offset)):
            if self.inline_metadata:
                group, valid_ms, reason = decision_metadata(row.event, row.event_ms, row.key,
                    self.run_id, row.partition, row.offset, row.wire_fields, self.live)
                row = Row(**{**row.asDict(), "decision_group": group,
                             "valid_time_ms": valid_ms, "input_rejection": reason})
            if row.input_rejection is not None:
                yield row
                continue
            event = row.event
            replay_time = event['replay_time_utc']
            next_clock = max(clock, int(datetime.fromisoformat(replay_time).timestamp() * 1000)
                             if replay_time else row.event_ms)
            target = ((next_clock + self.retention_ms) // MINUTE_MS,)
            if pending_bucket is not None and target != pending_bucket:
                self.expiries.updateValue(pending_bucket, (pending_ids,))
                pending_bucket = None
            if not fresh and next_clock // MINUTE_MS > clock // MINUTE_MS:
                for bucket, in elapsed_buckets(self.expiries, clock, next_clock):
                    entry = self.expiries.getValue((bucket,))
                    if entry is None:
                        continue
                    ids, = entry
                    for identifier in ids:
                        value = self.owners.getValue((identifier,))
                        if value is not None and value[1] <= next_clock:
                            self.owners.removeKey((identifier,))
                    self.expiries.removeKey((bucket,))
            clock = next_clock
            identifier = (event[fields.EVENT_ID],)
            owner = None if fresh else self.owners.getValue(identifier)
            if owner is None or owner[1] <= clock:
                expires = clock + self.retention_ms
                if pending_bucket is None:
                    pending_bucket = target
                    entry = None if fresh else self.expiries.getValue(target)
                    pending_ids = list(entry[0]) if entry else []
                pending_ids.append(identifier[0])
                self.owners.updateValue(identifier, (row.decision_group, expires))
                fresh = False
            elif owner[0] != row.decision_group:
                yield Row(**{**row.asDict(), 'cross_key_duplicate': True})
                continue
            yield row
        if pending_bucket is not None:
            self.expiries.updateValue(pending_bucket, (pending_ids,))
        if saved is None or clock > saved[0]:
            self.clock.update((clock,))

    def close(self):
        pass


class ActionDecisions(StatefulProcessor):
    def __init__(self, allowed_lateness_ms, seen_retention_ms, cache_last_order=False, replay_after=None):
        self.replay_after = replay_after
        self.allowed_lateness_ms = allowed_lateness_ms
        self.seen_retention_ms = seen_retention_ms
        self.cache_last_order = cache_last_order

    def init(self, handle):
        self.seen = handle.getMapState('seen_event_ids', 'event_id string', 'digest string, expires_ms long')
        self.expiry_buckets = handle.getMapState('seen_expiry_buckets', 'minute long', 'ids array<string>')
        self.replay_clock = handle.getValueState('seen_replay_clock', 'clock_ms long')
        self.last_order = handle.getValueState(
            'last_order', 'event_ms long, source string, seq long, partition int, offset long, session_id string')

    def handleInitialState(self, key, initialState, timerValues):
        self.last_order.update((initialState.event_ms, initialState.source, initialState.seq,
                                -1, -1, initialState.session_id))

    def advance_seen_clock(self, clock_ms, cache=None):
        saved = self.replay_clock.get() if cache is None else cache['clock']
        previous = saved[0] if saved else 0
        clock_ms = max(previous, clock_ms)
        minute = clock_ms // MINUTE_MS
        # A key idle beyond the last possible expiry has no live IDs.
        # Clear both per-key maps within the state transaction, never the session order.
        if cache is not None and saved and minute > (previous + self.seen_retention_ms) // MINUTE_MS:
            self.seen.clear()
            self.expiry_buckets.clear()
            cache['empty'] = True
        elif saved and minute > previous // MINUTE_MS:
            for bucket, in elapsed_buckets(self.expiry_buckets, previous, clock_ms):
                entry = self.expiry_buckets.getValue((bucket,))
                if entry is None:
                    continue
                ids, = entry
                for identifier in ids:
                    stored = self.seen.getValue((identifier,))
                    if stored is not None and stored[1] <= clock_ms:
                        self.seen.removeKey((identifier,))
                self.expiry_buckets.removeKey((bucket,))
        if clock_ms > previous:
            if cache is None:
                self.replay_clock.update((clock_ms,))
            else:
                cache['clock'] = (clock_ms,)
        return clock_ms

    def classify(self, event, event_ms, prior_max, partition, offset, last_order_cache=None, cache=None):
        event_id = (event[fields.EVENT_ID],)
        digest = hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()
        replay_time = event.get('replay_time_utc')
        clock_ms = (int(datetime.fromisoformat(replay_time).timestamp() * 1000) if replay_time
                    else max(event_ms, prior_max))
        # Flush before advancing the expiry cursor, including jumps past retention.
        if cache is not None and 'bucket' in cache and clock_ms // MINUTE_MS > cache['bucket'][0]:
            self.expiry_buckets.updateValue(cache.pop('bucket'), (cache.pop('ids'),))
        clock_ms = self.advance_seen_clock(clock_ms, cache)
        stored = None if cache is not None and cache.pop('empty', False) else self.seen.getValue(event_id)
        if stored is not None and clock_ms < stored[1]:
            return ('duplicate', None, None) if stored[0] == digest else (INVALID, 'conflicting_event_payload', None)
        expires_ms = clock_ms + self.seen_retention_ms
        self.seen.updateValue(event_id, (digest, expires_ms))
        bucket = (expires_ms // MINUTE_MS,)
        if cache is None:
            ids = self.expiry_buckets.getValue(bucket)
            self.expiry_buckets.updateValue(bucket, (ids[0] + [event_id[0]] if ids else [event_id[0]],))
        else:
            if cache.get('bucket') != bucket:
                if 'bucket' in cache:
                    self.expiry_buckets.updateValue(cache['bucket'], (cache['ids'],))
                ids = self.expiry_buckets.getValue(bucket)
                cache.update(bucket=bucket, ids=list(ids[0]) if ids else [])
            cache['ids'].append(event_id[0])
        order = decision_order(event, event_ms, partition, offset)
        previous = self.last_order.get() if last_order_cache is None else last_order_cache[0]
        use_key_order = (self.replay_after is not None and action_source(event) == 'replay'
                         and offset >= self.replay_after[str(partition)])
        if ((not use_key_order and prior_max > 0 and event_ms < prior_max - self.allowed_lateness_ms)
                or (previous is not None and order < previous[:-1])):
            return 'late', None, None
        session_id = session_id_after(previous[-1] if previous else None, previous[0] if previous else None,
                                      event[fields.EVENT_ID], event_ms)
        updated = (*order, session_id)
        if last_order_cache is None:
            self.last_order.update(updated)
        else:
            last_order_cache[0] = updated
        return 'accepted', None, session_id

    def handleInputRows(self, key, rows, timerValues):
        prior_max = timerValues.getCurrentWatermarkInMs()
        # Scope buffers to this key and this invocation only.
        cache = last_order_cache = None
        for row in sorted(rows, key=lambda item: (item.partition, item.offset)):
            started = perf_counter_ns()
            event = dict(row.event or {})
            event.pop('_corrupt_record', None)
            reason = row.input_rejection
            status = INVALID
            session_id = None
            if row.cross_key_duplicate:
                status = 'duplicate'
            elif reason is None:
                if cache is None:
                    initial_clock = self.replay_clock.get()
                    initial_order = self.last_order.get()
                    cache = {'clock': initial_clock, 'empty': initial_clock is None}
                    last_order_cache = [initial_order]
                status, reason, session_id = self.classify(event, row.event_ms, prior_max, row.partition,
                                                           row.offset, last_order_cache, cache)
            elapsed_us = (perf_counter_ns() - started) // 1000
            yield Row(partition=row.partition, offset=row.offset, broker_ms=row.broker_ms, key=row.key,
                      status=status, rejection_reason=reason, event_json=json.dumps(event), session_id=session_id,
                      classified_ms=time_ns() // 1_000_000, classify_us=elapsed_us)
        if cache is None:
            return
        if 'bucket' in cache:
            self.expiry_buckets.updateValue(cache['bucket'], (cache['ids'],))
        if cache['clock'] != initial_clock:
            self.replay_clock.update(cache['clock'])
        if last_order_cache[0] != initial_order:
            self.last_order.update(last_order_cache[0])

    def close(self):
        pass


def decision_metadata(event, event_ms, key, run_id, partition, offset, wire_fields, live):
    payload = (event.asDict() if hasattr(event, "asDict") else dict(event or {}))
    reason = rejection_reason(payload, event_ms, key, run_id,
                              wire_fields=set(wire_fields or ()), live=live)
    group = ('invalid', partition, offset) if reason else decision_group(payload, key, run_id)
    return json.dumps(group, separators=(',', ':')), event_ms if reason is None else None, reason


def decisions(frame, allowed_lateness_ms, run_id, live=False, *, seen_retention_ms=DEFAULT_RETENTION_SECONDS * 1000,
              trim_shuffle_payload=False, cache_last_order=False, initial_sessions=None,
              owner_buckets=EVENT_OWNER_BUCKETS, inline_metadata=False, replay_after=None):
    if type(owner_buckets) is not int or not 1 <= owner_buckets <= EVENT_OWNER_BUCKETS:
        raise ValueError('Event owner buckets must be an integer between 1 and 1024')
    # Only valid events advance the clock. ProcessingTime keeps late inputs visible.
    metadata = F.udf(decision_metadata, StructType([
        StructField('group', StringType()), StructField('valid_time_ms', LongType()),
        StructField('rejection_reason', StringType()),
    ]))
    if inline_metadata:
        timed = (frame.withColumn('wire_fields', F.json_object_keys('value'))
                 .withColumn('valid_time_ms', F.lit(None).cast('long'))
                 .withColumn('decision_group', F.lit(None).cast('string'))
                 .withColumn('input_rejection', F.lit(None).cast('string')))
    else:
        timed = frame.withColumn('metadata', metadata('event', 'event_ms', 'key', F.lit(run_id),
                    'partition', 'offset', F.json_object_keys('value'), F.lit(live)))
        timed = (timed.withColumn('valid_time_ms', F.col('metadata.valid_time_ms'))
                 .withColumn('decision_group', F.col('metadata.group'))
                 .withColumn('input_rejection', F.col('metadata.rejection_reason')).drop('metadata'))
    timed = (timed.withColumn('cross_key_duplicate', F.lit(False))
             .withColumn('owner_bucket', F.pmod(F.xxhash64(F.col(f'event.{fields.EVENT_ID}')),
                                                F.lit(owner_buckets))))
    if trim_shuffle_payload:
        timed = timed.select('partition', 'offset', 'broker_ms', 'key', 'event', 'event_ms',
                             'valid_time_ms', 'decision_group', 'input_rejection', 'cross_key_duplicate', 'owner_bucket',
                             *(['wire_fields'] if inline_metadata else []))
    timed = timed.groupBy('owner_bucket').transformWithState(
        EventOwners(seen_retention_ms, inline_metadata, run_id, live), timed.schema, 'append', 'None')
    if trim_shuffle_payload:
        timed = timed.drop('owner_bucket')
    timed = timed.withColumn('clock_time', F.timestamp_millis('valid_time_ms')).drop('valid_time_ms', 'wire_fields')
    timed = timed.withColumn('clock_time', F.when(~F.col('cross_key_duplicate'), F.col('clock_time')))
    return timed.withWatermark('clock_time', '0 seconds').groupBy('decision_group').transformWithState(
        ActionDecisions(allowed_lateness_ms, seen_retention_ms, cache_last_order, replay_after),
        'partition int, offset long, broker_ms long, key string, status string, rejection_reason string, '
        'event_json string, session_id string, classified_ms long, classify_us long',
        'append', 'ProcessingTime',
        initialState=initial_sessions.groupBy('decision_group') if initial_sessions is not None else None)
