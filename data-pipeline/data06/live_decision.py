"""Live web actions only. No SparkSession, polling delay or replay checkpoint."""
import argparse
import hashlib
import json
import math
import os
import time
from contextlib import closing
from datetime import datetime
from types import SimpleNamespace

import refined
from confluent_kafka import Consumer, KafkaError, KafkaException, Producer
from confluent_kafka import TopicPartition as TP
from confluent_kafka.admin import AdminClient, ConfigResource
from delta_contract import batch_replay_time
from live_recovery import ordered_records, restore_bound
from replay_policy import DEFAULT_RETENTION_SECONDS, WEB_QUEUE_MAX_SECONDS
from spark_decision import ActionDecisions, EventOwners, Row, decision_metadata


class Table:
    """Adapter for the existing pure Python state processors. None is a tombstone."""

    def __init__(self, state, changes, scope, name):
        self.data = state.setdefault((scope, name), {})
        self.prefix = (scope, name)
        self.changes = changes

    def getValue(self, key):
        return self.data.get(key)

    def updateValue(self, key, value):
        self.data[key] = value
        self.changes[json.dumps((*self.prefix, key))] = json.dumps(value)

    def removeKey(self, key):
        self.data.pop(key, None)
        self.changes[json.dumps((*self.prefix, key))] = None

    def get(self):
        return self.getValue(())

    def update(self, value):
        self.updateValue((), value)

    def keys(self):
        return self.data.keys()

    def clear(self):
        for key in list(self.data):
            self.removeKey(key)


class Handle:
    def __init__(self, state, changes, scope):
        self.args = (state, changes, scope)

    def getMapState(self, name, *_):
        return Table(*self.args, name)

    getValueState = getMapState


def normalize_ids(event):
    for name in ('product_id', 'category_id'):
        value = event[name]
        if value is not None:
            if type(value) not in (str, int) or not -(2**63) <= int(value) < 2**63:
                raise ValueError(name)
            event[name] = int(value)


def parse(record, run):
    part, offset = record.partition(), record.offset()
    try:
        wire = json.loads(record.value())
        key = record.key().decode()
        event = {k: wire.get(k) for k in {**refined.EVENT_FIELDS, **refined.ACTION_MESSAGE_FIELDS}}
        if event['schema_version'] == '2':
            event.update(event_time_utc=event['occurred_at'], replay_time_utc=event['replay_clock_at'],
                         produced_at_utc=event['produced_at'])
        event['event_time'] = event['event_time_utc'] or event['event_time']
        normalize_ids(event)
        if type(event['sequence']) is not int:
            raise ValueError('sequence')
        if event['price'] is not None:
            event['price'] = float(event['price'])
            if not math.isfinite(event['price']):
                raise ValueError('price')
        stamp = int(datetime.fromisoformat(event['event_time']).timestamp() * 1000)
        group, valid, reason = decision_metadata(event, stamp, key, run, part, offset, wire.keys(), True)
    except (AttributeError, ValueError, TypeError, OverflowError, OSError):
        group, valid, reason = 'invalid', None, 'malformed_payload'
        event, key, stamp = {}, '', None
    return Row(event=event, event_ms=stamp, key=key, partition=part, offset=offset,
               broker_ms=record.timestamp()[1], input_rejection=reason, valid_time_ms=valid,
               decision_group=group, cross_key_duplicate=False)


LATE_MS = 60_000
QUEUE_MS = WEB_QUEUE_MAX_SECONDS * 1000


def queued_view_window(row, previous, prior):
    """Allow bounded publication delay only for the next ordered live view."""
    event = row.event
    if (previous is None or row.input_rejection or row.valid_time_ms is None
            or event.get('source') != 'web' or event.get('schema_version') != '2'
            or event.get('event_type') != 'view' or event.get('replay_run_id') is not None
            or event.get('replay_clock_at') != event.get('occurred_at')
            or row.partition != previous[3] or row.offset <= previous[4]
            or event['sequence'] != previous[2] + 1 or row.event_ms < previous[0]
            or prior - row.event_ms <= LATE_MS or prior - row.event_ms > QUEUE_MS):
        return LATE_MS
    try:
        produced = datetime.fromisoformat(event['produced_at'])
        if produced.tzinfo is None:
            return LATE_MS
        produced_ms = int(produced.timestamp() * 1000)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return LATE_MS
    # Production must be contemporaneous with the view. Never rewrite event time.
    if not (row.event_ms <= produced_ms <= row.event_ms + LATE_MS
            and produced_ms <= row.broker_ms <= row.event_ms + QUEUE_MS):
        return LATE_MS
    return min(QUEUE_MS, LATE_MS + row.broker_ms - produced_ms)


def judge(row, state, changes, prior, retention):
    """Historical Spark handoff must reproduce the original verdicts."""
    return _judge(row, state, changes, prior, ActionDecisions(LATE_MS, retention))


def judge_live(row, state, changes, prior, retention):
    window = LATE_MS
    if row.valid_time_ms is not None and prior - row.valid_time_ms > LATE_MS:
        previous = Table(state, changes, row.decision_group, 'last_order').get()
        window = queued_view_window(row, previous, prior)
    return _judge(row, state, changes, prior, ActionDecisions(window, retention))


def _judge(row, state, changes, prior, rule):
    owner = EventOwners(rule.seen_retention_ms)
    bucket = hashlib.sha256(str(row.event.get('event_id')).encode()).hexdigest()[:3]
    owner.init(Handle(state, changes, 'owner-' + bucket))
    rows = list(owner.handleInputRows(None, [row], None))
    rule.init(Handle(state, changes, row.decision_group))
    # Both generators flush buffered state after their final yield.
    timer = SimpleNamespace(getCurrentWatermarkInMs=lambda: prior)
    verdict, = rule.handleInputRows(None, rows, timer)
    return verdict


def validate_topics(config, args):
    admin = AdminClient(config)
    topics = admin.list_topics(timeout=10).topics
    names = (args.topic, args.refined_topic) if args.check_handoff else (args.topic, args.refined_topic, args.journal)
    if not args.journal.startswith('live-judge-') or not args.run_id.strip():
        raise ValueError('Use a dedicated live-judge-* journal and a non-empty run ID')
    if len({args.topic, args.refined_topic, args.journal}) != 3 or any(not n or n not in topics or topics[n].error for n in names):
        raise ValueError('Three distinct pre-created topics required')
    count = len(topics[args.topic].partitions)
    if not count or len(topics[args.refined_topic].partitions) != count or (
            not args.check_handoff and len(topics[args.journal].partitions) != 1):
        raise ValueError('Input/output partitions must match and journal must have one partition')
    if args.retained_handoff:
        source = ConfigResource('TOPIC', args.topic)
        config = admin.describe_configs([source])[source].result(timeout=10)
        if config['message.timestamp.type'].value != 'LogAppendTime':
            raise ValueError('Retained bootstrap requires broker append times')
    if args.check_handoff:
        return count
    resource = ConfigResource('TOPIC', args.journal)
    settings = admin.describe_configs([resource])[resource].result(timeout=10)
    if settings['cleanup.policy'].value != 'compact':
        raise ValueError('Journal must be compact-only')
    return count


def check_positions(c, args, ends, batch):
    for i in range(len(ends)):
        low, high = c.get_watermark_offsets(TP(args.topic, i), timeout=10)
        if not low <= ends[str(i)] <= high:
            raise ValueError('Live input gap or truncation, refusing reset')
        _, tail = c.get_watermark_offsets(TP(args.refined_topic, i), timeout=10)
        if batch is None and tail:
            raise ValueError('Existing output requires a verified Spark handoff')


class Owner:
    """Elect one active owner via the journal partition. Kafka fences old producers."""

    def __init__(self, consumer):
        self.consumer = consumer
        self.active = False

    def assigned(self, consumer, partitions):
        if partitions:
            consumer.incremental_assign(partitions)
            consumer.pause(partitions)
            self.active = True

    def revoked(self, consumer, partitions):
        if partitions:
            self.active = False

    def poll(self, seconds=0):
        message = self.consumer.poll(seconds)
        if message is not None and message.error():
            raise KafkaException(message.error())

    def check(self):
        self.poll()
        if not self.active:
            raise RuntimeError('Lost live ownership')


class Reader:
    def __init__(self, source, owner):
        self.source = source
        self.owner = owner

    def poll(self, timeout):
        self.owner.check()
        return self.source.poll(timeout)


def frozen_rows(c, owner, topic, i, bounds):
    from live_recovery import _entries
    low, high = bounds
    c.assign([TP(topic, i, low)])
    for m in _entries(Reader(c, owner), high, time, KafkaError):
        if m.partition() != i or not low <= m.offset() < high:
            raise ValueError('Live topic moved during handoff')
        yield m


def match_partition(c, owner, args, i, bounds):
    source, clean = bounds
    raw = list(frozen_rows(c, owner, args.topic, i, source))
    if len(raw) != source[1] - source[0] or any(m.offset() != n for n, m in enumerate(raw, source[0])):
        raise ValueError('Gap in retained live input')
    pairs = []
    for m in frozen_rows(c, owner, args.refined_topic, i, clean):
        d = json.loads(m.value())
        off = d['origin_offset']
        if (d['run_id'] != args.run_id or d['origin_partition'] != i or type(off) is not int
                or not source[0] <= off < source[1] or (pairs and off != pairs[-1][0].offset() + 1)):
            raise ValueError('Foreign, missing or duplicate Spark origin')
        r = raw[off - source[0]]
        if r.timestamp()[1] != d['origin_broker_ms'] or r.timestamp()[1] < 0:
            raise ValueError('Origin timestamp mismatch')
        pairs.append((r, d))
    if not pairs or pairs[-1][0].offset() + 1 != source[1]:
        raise ValueError('Spark has not drained the input')
    if pairs[0][0].offset() > source[0] and clean[0] == 0:
        raise ValueError('Missing prefix without retention evidence')
    if any(a.timestamp()[1] > b.timestamp()[1] for a, b in zip(raw, raw[1:])):
        raise ValueError('Broker clock moved backwards')
    return pairs


def retained_handoff(c, args, count, state, owner):
    def snapshot():
        return [(c.get_watermark_offsets(TP(args.topic, i), timeout=10),
                 c.get_watermark_offsets(TP(args.refined_topic, i), timeout=10)) for i in range(count)]

    bounds = snapshot()
    ends = {str(i): pair[0][1] for i, pair in enumerate(bounds)}
    if ends != args.handoff or sum(hi - lo for pair in bounds for lo, hi in pair) > 50000:
        raise ValueError('Stale handoff or bootstrap size limit exceeded')
    parts = [match_partition(c, owner, args, i, pair) for i, pair in enumerate(bounds)]
    changes, clock = rebuild_suffix(parts, args, state, owner)
    if snapshot() != bounds:
        raise ValueError('Live boundaries moved during recovery')
    return sum(ends.values()), clock, ends, changes


def rebuild_suffix(parts, args, state, owner):
    from recent_actions import SESSION_GAP_MS
    previous = max(p[0][0].timestamp()[1] for p in parts)
    guard = max(args.retention_ms, SESSION_GAP_MS) + 2 * WEB_QUEUE_MAX_SECONDS * 1000
    records = sorted((pair for p in parts for pair in p),
                     key=lambda pair: (pair[0].timestamp()[1], pair[0].partition(), pair[0].offset()))
    start = None
    for index, (m, _) in enumerate(records):
        stamp = m.timestamp()[1]
        if stamp - previous > guard:
            start = index
        previous = max(previous, stamp)
    if start is None:
        raise ValueError('No proven idle window across retained partitions')
    changes, clock = {}, 0
    for m, data in records:
        owner.check()
        row = parse(m, args.run_id)
        if row.valid_time_ms is None or abs(row.valid_time_ms - row.broker_ms) > WEB_QUEUE_MAX_SECONDS * 1000:
            raise ValueError('Cannot verify retained live clock')
        replay = row.event.get('replay_time_utc')
        if replay and abs(datetime.fromisoformat(replay).timestamp() * 1000 - row.broker_ms) > WEB_QUEUE_MAX_SECONDS * 1000:
            raise ValueError('Unverified live replay clock')
        verdict = judge(row, state, changes, clock, args.retention_ms)
        if (row.event['event_id'], verdict.status, verdict.session_id) != (
                data['event_id'], data['status'], data['session_id']):
            raise ValueError('Cannot reproduce retained Spark decision')
        clock = max(clock, row.valid_time_ms)
    if len(changes) > 50000:
        raise ValueError('Snapshot exceeds initial transaction budget')
    print('LIVE_HANDOFF_CHECKED', len(records), 'state_changes', len(changes), flush=True)
    return changes, clock


def handoff(c, args, count, state, owner):
    """Rebuild only from the stopped, drained Spark writer. Never republish its rows."""
    changes = {}
    ends = dict.fromkeys(map(str, range(count)), 0)
    tails = {}
    for i in range(count):
        low, high = c.get_watermark_offsets(TP(args.refined_topic, i), timeout=10)
        _, source_end = c.get_watermark_offsets(TP(args.topic, i), timeout=10)
        if low or high != args.handoff[str(i)] or high != source_end:
            raise ValueError('Spark history truncated or does not match frozen boundary')
        tails[str(i)] = high
    clock = 0
    c.assign([TP(args.refined_topic, i, 0) for i in range(count)])
    rows = ordered_records(Reader(c, owner), ends, args.refined_topic, TP, KafkaError)
    while ends != tails:
        record = next(rows)
        data = json.loads(record.value())
        i = str(record.partition())
        if (data['run_id'] != args.run_id or data['origin_partition'] != record.partition()
                or data['origin_offset'] != ends[i] or ends[i] >= tails[i]):
            raise ValueError('Spark handoff origin mismatch')
        if data['status'] != 'invalid':
            row = parse(record, args.run_id)
            verdict = judge(row, state, changes, clock, args.retention_ms)
            if (verdict.status, verdict.session_id) != (data['status'], data['session_id']):
                raise ValueError('Cannot reproduce prior Spark decision, refusing cutover')
            clock = max(clock, row.valid_time_ms or 0)
        ends[i] += 1
    for i in range(count):
        if c.get_watermark_offsets(TP(args.refined_topic, i), timeout=10)[1] != ends[str(i)]:
            raise ValueError('Spark writer still active')
    return sum(ends.values()), clock, ends, changes


def commit(writer, changes, cursor, output=None):
    p, owner, args, contract = writer
    p.begin_transaction()
    if output:
        key, value, part = output
        p.produce(args.refined_topic, partition=part, key=key, value=value)
    for key, value in changes.items():
        p.produce(args.journal, partition=0, key=key, value=value)
    p.produce(args.journal, partition=0, key='contract', value=json.dumps(contract))
    p.produce(args.journal, partition=0, key='cursor', value=json.dumps(cursor))
    owner.check()
    # Never continue with speculative memory on an ambiguous commit.
    p.commit_transaction(30)


def process(c, p, owner, args, count):
    contract = [args.run_id, args.topic, args.refined_topic, count, args.retention_ms, args.judge_run_id]
    writer = (p, owner, args, contract)
    state, batch, clock, ends, _ = restore_bound(c, args.journal, count, ((TP, KafkaError), time), contract)
    if batch is None and args.handoff:
        bootstrap = retained_handoff if args.retained_handoff else handoff
        batch, clock, ends, changes = bootstrap(c, args, count, state, owner)
        check_positions(c, args, ends, batch)
        commit(writer, changes, [batch, clock, ends])
    check_positions(c, args, ends, batch)
    if batch is None:
        batch = 0
        commit(writer, {}, [batch, clock, ends])
    c.assign([TP(args.topic, int(i), v) for i, v in ends.items()])
    owner.check()
    print('LIVE_READY', batch, ends, flush=True)
    for record in ordered_records(Reader(c, owner), ends, args.topic, TP, KafkaError):
        changes = {}
        row = parse(record, args.run_id)
        verdict = judge_live(row, state, changes, clock, args.retention_ms)
        event = json.loads(verdict.event_json)
        batch += 1
        key, value, part, offset = refined.decision_message(
            args, batch, verdict, event, verdict.status, verdict.rejection_reason,
            verdict.session_id, batch_replay_time([(event, verdict.status)]))
        ends[str(part)] = offset + 1
        boundary = {'origin_end_offsets': ends, 'cutoff_ms': clock - QUEUE_MS}
        output = (key, json.dumps({**json.loads(value), 'session_cleanup_boundary': boundary}), part)
        clock = max(clock, row.valid_time_ms or 0)
        commit(writer, changes, [batch, clock, ends], output)
        print('LIVE_COMMITTED', batch, part, offset, verdict.status, refined.now_ms(), flush=True)


def run_once(args):
    config = {'bootstrap.servers': args.kafka, 'allow.auto.create.topics': False}
    count = validate_topics(config, args)
    if args.handoff is not None and (not isinstance(args.handoff, dict)
            or set(args.handoff) != set(map(str, range(count)))
            or any(type(v) is not int or v < 0 for v in args.handoff.values()) or not sum(args.handoff.values())):
        raise ValueError('Invalid handoff positions')
    identity = 'live-judge-' + args.topic
    options = {**config, 'enable.auto.commit': False, 'enable.auto.offset.store': False,
               'isolation.level': 'read_committed', 'fetch.wait.max.ms': 20}
    if args.check_handoff:
        with closing(Consumer({**options, 'group.id': identity + '-audit', 'auto.offset.reset': 'error',
                               'enable.partition.eof': True})) as reader:
            bootstrap = retained_handoff if args.retained_handoff else handoff
            result = bootstrap(reader, args, count, {}, SimpleNamespace(check=lambda: None))
            print('LIVE_HANDOFF_VERIFIED', result[2], flush=True)
        return
    with closing(Consumer({**options, 'group.id': identity, 'auto.offset.reset': 'latest',
                           'partition.assignment.strategy': 'cooperative-sticky',
                           'session.timeout.ms': 10000, 'heartbeat.interval.ms': 2000})) as election:
        owner = Owner(election)
        election.subscribe([args.journal], on_assign=owner.assigned,
                           on_revoke=owner.revoked, on_lost=owner.revoked)
        while not owner.active:
            owner.poll(0.25)
        producer = Producer({'bootstrap.servers': args.kafka, 'transactional.id': identity, 'linger.ms': 0})
        producer.init_transactions(45)
        owner.check()
        with closing(Consumer({**options, 'group.id': identity + '-reader', 'auto.offset.reset': 'error',
                               'enable.partition.eof': True})) as reader:
            process(reader, producer, owner, args, count)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('RUN_ID', 'ACTION_TOPIC', 'REFINED_TOPIC', 'KAFKA_BOOTSTRAP_SERVERS', 'LIVE_STATE_TOPIC'):
        parser.add_argument('--' + name.lower().replace('_', '-'), default=os.getenv(name),
                            required=not os.getenv(name))
    parser.add_argument('--handoff', type=json.loads, help='Frozen Spark origin end offsets as JSON')
    parser.add_argument('--retained-handoff', action='store_true')
    parser.add_argument('--check-handoff', action='store_true', help='Read only, no election or producer')
    args = parser.parse_args()
    if (args.retained_handoff or args.check_handoff) and not args.handoff:
        parser.error('Frozen origin ends are required')
    args.topic, args.kafka, args.journal = args.action_topic, args.kafka_bootstrap_servers, args.live_state_topic
    if (args.topic, args.refined_topic) != ('rec_behavior_live', 'rec_behavior_live_clean'):
        parser.error('Only the dedicated live topic pair is supported')
    args.judge_run_id = args.run_id + '-kafka-judge'
    args.retention_ms = int(os.getenv('DATA06_DECISION_ID_RETENTION_SECONDS', DEFAULT_RETENTION_SECONDS)) * 1000
    if args.retention_ms <= 0:
        parser.error('Positive retention required')
    while True:
        try:
            run_once(args)
            if args.check_handoff:
                return
        except (KafkaException, RuntimeError, TimeoutError) as exc:
            if args.check_handoff:
                raise
            print('LIVE_RESTORE_RETRY', type(exc).__name__, str(exc)[:200], flush=True)
            time.sleep(2)


if __name__ == '__main__':
    main()
