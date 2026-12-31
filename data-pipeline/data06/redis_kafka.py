"""Local Redis sink that polls refined Kafka without scheduling Spark microbatches."""
import fcntl
import json
import os
import sqlite3
from contextlib import closing
from types import SimpleNamespace

from confluent_kafka import Consumer, KafkaException, OFFSET_INVALID, TopicPartition

from redis_connection import connect_redis
from refined import INVALID, REDIS_APPLY, apply_redis_pipeline, in_recovery_snapshot, now_ms, record_session_positions
from recent_actions import ConversionRequests, serving_requests
from redis_recovery_ready import run_after_redis_recovery
from session_lifecycle import DEFAULT_SAFETY_TTL_SECONDS, applied_boundary, cleanup_sessions, retain_sessions


def group_id(args, recovery):
    from replay_policy import redis_group_id
    return redis_group_id(args.run_id, recovery, os.getenv('DATA06_REDIS_GROUP_ID'))


from time import perf_counter
from collections import defaultdict

class Reads:
    def __init__(self, client, times):
        self.client = client
        self.connection_pool = client.connection_pool
        self.cache = {}
        self.times = times

    def _read(self, name, *args):
        token = (name, args)
        if token in self.cache:
            return self.cache.pop(token)
        start = perf_counter()
        value = getattr(self.client, name)(*args)
        self.times['read'].append(perf_counter()-start)
        return value

    def get(self,*args): return self._read('get',*args)
    def hget(self,*args): return self._read('hget',*args)
    def lrange(self,*args): return self._read('lrange',*args)

    def chunks(self, rows, run_id, enabled):
        from refined import user_key, redis_message_key, session_keys
        if not enabled:
            yield rows
            return
        i = 0
        while i < len(rows):
            calls, users, sessions = [], set(), set()
            first = i
            while i < len(rows) and i-first < 16:
                row = rows[i]
                user = user_key(run_id, redis_message_key(row))
                session, actions = session_keys(row.session_id)
                if user in users or session in sessions:
                    break
                users.add(user)
                sessions.add(session)
                calls.extend([('get',(user,)),('hget',(session,'run_id')),('lrange',(actions,0,-1))])
                i += 1
            start = perf_counter()
            with self.client.pipeline(transaction=False) as pipe:
                for name,args in calls:
                    getattr(pipe,name)(*args)
                values = pipe.execute()
            self.times['read'].append(perf_counter()-start)
            self.cache = dict(zip(calls,values))
            yield rows[first:i]
            self.cache.clear()

def timings(times):
    import math
    result = {}
    for key,values in times.items():
        xs = sorted(values)
        result[key] = [len(xs),round(sum(xs)*1000,2),round(xs[math.ceil(.95*len(xs))-1]*1000,2)]
    return result

def apply_replay_groups(client, apply, run_id, events, emit, requests, prefetch=True, times=None):
    # Independent users only. Never let the consumer commit before all writes finish.
    from concurrent.futures import ThreadPoolExecutor
    from threading import Lock
    from recent_actions import replay_sample
    from refined import redis_message_key
    def write(rows, notify):
        return apply_redis_pipeline(client, apply, run_id, rows, notify, requests=requests)
    if times is None:
        times = defaultdict(list)
    def measured(rows, notify, batch_writes):
        lookup = Reads(client,times)
        def save(**kw):
            start = perf_counter()
            result = apply(**kw)
            times['write'].append(perf_counter()-start)
            return result
        def publish(*args):
            start = perf_counter()
            sent = requests.publish(*args)
            if sent:
                times['publish'].append(perf_counter()-start)
            return sent
        req = SimpleNamespace(ttl=requests.ttl, publish=publish)
        a = b = 0
        for chunk in lookup.chunks(rows,run_id,prefetch):
            if not batch_writes or len(chunk) == 1:
                x,y = apply_redis_pipeline(lookup,save,run_id,chunk,notify,requests=req)
                a += x
                b += y
                continue
            # Replay-only, distinct users. Prediction owners remain fully synchronous.
            # Retain each Lua script's compare-and-set and count only real acknowledgements.
            for pos in range(0, len(chunk), 8):
                subset = chunk[pos:pos+8]
                pending = []
                def stage(event, read_at, computed_at, _):
                    pending.append((event, read_at, computed_at))
                with client.pipeline(transaction=False) as pipe:
                    def enqueue(**kw):
                        apply(client=pipe, **kw)
                        return True  # staged only; no externally visible acknowledgement
                    queued, ignored = apply_redis_pipeline(lookup,enqueue,run_id,subset,stage,requests=req)
                    if queued != len(pending) or queued != len(pipe.command_stack):
                        raise RuntimeError('Unexpected Redis pipeline length')
                    start = perf_counter()
                    results = pipe.execute()
                    ack = now_ms()
                    if queued:
                        times['write_group'].append(perf_counter()-start)
                if len(results) != len(pending) or any(r not in (0,1) for r in results):
                    raise RuntimeError('Incomplete Redis response')
                b += ignored
                error = None
                for result, item in zip(results, pending):
                    if result:
                        a += 1
                        try:
                            notify(*item, ack)
                        except Exception as exc:
                            error = exc
                    else:
                        b += 1
                if error is not None:
                    raise error
        return a,b
    if (run_id != 'nov-full-20261212' or len(events)<16 or not hasattr(requests,'permille')
            or client.connection_pool.connection_kwargs.get('db', 0) not in (0,'0')
            or any(getattr(e,'source',None) in ('web','loadtest') or not e.session_id
                   or getattr(e,'user_id',None) is None for e in events)):
        return write(events,emit)
    owners, predict = {}, set()
    for e in events:
        key=redis_message_key(e)
        if owners.setdefault(e.session_id,key)!=key:
            return write(events,emit)
        if replay_sample(e.session_id,requests.permille):
            predict.add(key)
    lanes=[[] for _ in range(5)]
    assigned={}
    for e in events:
        key=redis_message_key(e)
        index=0 if key in predict else assigned.setdefault(key,1+len(assigned)%4)
        lanes[index].append(e)
    lock=Lock()
    def notify(*args):
        with lock:
            emit(*args)
    with ThreadPoolExecutor(max_workers=len(lanes)) as pool:
        results=[pool.submit(measured,rows,notify,i != 0 and prefetch) for i,rows in enumerate(lanes) if rows]
        counts=[r.result() for r in results]
    return sum(a for a,b in counts),sum(b for a,b in counts)


class _AssignedSource:
    def __init__(self, source):
        self.source = source
        self.lost = False

    def _check_assignment(self):
        if self.lost:
            print("REDIS_REJOIN_REQUIRED assignment_lost", flush=True)
            raise SystemExit(75)

    def consume(self, *, num_messages, timeout):
        # Drain buffered records without waiting for a full batch. A rebalance
        # callback may run inside either call, even when no records are returned.
        self._check_assignment()
        records = self.source.consume(num_messages=num_messages, timeout=0)
        self._check_assignment()
        if not records and timeout > 0:
            records = self.source.consume(num_messages=num_messages, timeout=min(timeout, 0.01))
            self._check_assignment()
        return records


def consume_group(args, recovery, config, client):
    group = group_id(args, recovery)
    settings = {
        'group.protocol': 'classic',
        **({'partition.assignment.strategy':'roundrobin'} if args.run_id=='nov-full-20261212' else {}),
        'session.timeout.ms': args.redis_session_timeout_ms,
        'heartbeat.interval.ms': args.redis_heartbeat_interval_ms,
    }

    def group_event(event, partitions):
        assigned.lost = assigned.lost or event == "lost"
        print('DATA06_REDIS_GROUP ' + json.dumps({
            'event': event, 'group': group, 'at_ms': now_ms(),
            'partitions': sorted(partition.partition for partition in partitions),
        }), flush=True)

    # Always validate the stored position. A truncated Kafka range must fail closed.
    with closing(Consumer({**config, **settings, 'group.id': group})) as source:
        def on_assign(consumer, partitions):
            positions = {}
            committed = consumer.committed(partitions, timeout=10)
            for partition in committed:
                number = str(partition.partition)
                beginning, end = consumer.get_watermark_offsets(partition, timeout=10)
                if partition.error is not None:
                    raise KafkaException(partition.error)
                offset = partition.offset
                if offset == OFFSET_INVALID:
                    offset = recovery['restart_offsets'][number] if recovery else 0
                if not beginning <= offset <= end:
                    raise ValueError(f'Redis consumer checkpoint outside Kafka retention: {partition}')
                partition.offset = offset
                positions[number] = offset
            consumer.assign(committed)
            print('DATA06_REDIS_READY ' + json.dumps({'positions': positions, 'group': group, 'settings': settings}),
                  flush=True)
            group_event('assigned', committed)

        def commit(positions):
            offsets = [TopicPartition(args.refined_topic, int(partition), offset)
                       for partition, offset in positions.items()]
            for result in source.commit(offsets=offsets, asynchronous=False):
                if result.error is not None:
                    raise KafkaException(result.error)

        assigned = _AssignedSource(source)
        source.subscribe(
            [args.refined_topic], on_assign=on_assign,
            on_revoke=lambda _, partitions: group_event('revoked', partitions),
            on_lost=lambda _, partitions: group_event('lost', partitions),
        )
        poll_records(args, recovery, assigned, client, commit)


def _consume_supervised(args, recovery, config, client):
    from confluent_kafka import KafkaError
    try:
        consume_group(args, recovery, config, client)
    except KafkaException as exc:
        error = exc.args[0]
        if error.fatal() or not (error.retriable() or error.code() in (
            KafkaError.NOT_COORDINATOR, KafkaError.COORDINATOR_NOT_AVAILABLE,
            KafkaError.COORDINATOR_LOAD_IN_PROGRESS, KafkaError.UNKNOWN_MEMBER_ID,
            KafkaError.REBALANCE_IN_PROGRESS, KafkaError.ILLEGAL_GENERATION,
            KafkaError._ASSIGNMENT_LOST, KafkaError._TIMED_OUT,
            KafkaError._TRANSPORT, KafkaError._ALL_BROKERS_DOWN,
        )):
            raise
        # Supervisor restarts from validated group offsets. Never commit on loss.
        print('REDIS_REJOIN_REQUIRED', error.name(), flush=True)
        raise SystemExit(75) from exc


def consume(args, root, recovery):
    config = {'bootstrap.servers': args.kafka, 'group.id': f'{args.run_id}-redis-direct',
              'enable.auto.commit': False, 'enable.auto.offset.store': False,
              'auto.offset.reset': 'error', 'allow.auto.create.topics': False,
              'isolation.level': 'read_committed'}
    with connect_redis(args.redis_url, decode_responses=True, socket_timeout=5,
                       db=1 if getattr(args, 'live_action_clock', False) else 0) as client:
        if args.redis_direct_offsets == 'kafka':
            _consume_supervised(args, recovery, config, client)
            return

        suffix = f"-{recovery['generation']}" if recovery else ''
        checkpoint = root / f'redis-direct{suffix}.sqlite'
        with checkpoint.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with closing(sqlite3.connect(checkpoint)) as db, closing(Consumer(config)) as source:
                poll_local(args, recovery, db, source, client)


def poll_local(args, recovery, db, source, client):
    topic = source.list_topics(args.refined_topic, timeout=15).topics.get(args.refined_topic)
    if topic is None or topic.error is not None or not topic.partitions:
        raise ValueError('Refined topic has no partitions')
    ranges = {str(partition): source.get_watermark_offsets(TopicPartition(args.refined_topic, partition), timeout=15)
              for partition in sorted(topic.partitions)}
    db.execute('CREATE TABLE IF NOT EXISTS checkpoint (id INTEGER PRIMARY KEY, topic TEXT, positions TEXT)')
    saved = db.execute('SELECT topic, positions FROM checkpoint WHERE id = 1').fetchone()
    if saved and saved[0] != args.refined_topic:
        raise ValueError('Direct Redis checkpoint belongs to a different topic')
    positions = json.loads(saved[1]) if saved else (recovery['restart_offsets'] if recovery else
                {partition: bounds[0] for partition, bounds in ranges.items()})
    if positions.keys() != ranges.keys():
        raise ValueError('Kafka partitions changed during this replay')
    for partition, (beginning, end) in ranges.items():
        if not beginning <= positions[partition] <= end:
            raise ValueError('Direct Redis checkpoint falls outside retained Kafka offsets')
    source.assign([TopicPartition(args.refined_topic, int(partition), positions[partition]) for partition in ranges])

    print('DATA06_REDIS_READY ' + json.dumps({'positions': positions}), flush=True)

    def commit(updated):
        positions.update(updated)
        with db:
            db.execute('INSERT OR REPLACE INTO checkpoint VALUES (1, ?, ?)',
                       (args.refined_topic, json.dumps(positions)))

    poll_records(args, recovery, source, client, commit, dict(positions))


def poll_records(args, recovery, source, client, commit, progress=None):
    from prometheus_client import Histogram, start_http_server
    apply_delay = Histogram(
        "team5_redis_apply_duration_seconds",
        "Elapsed time from original Kafka broker append to successful Redis write acknowledgement.",
        buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 7.5, 10, 15, 20, 30, 45, 60, 120, 300),
    )
    start_http_server(9110)
    apply = client.register_script(REDIS_APPLY)
    requests = serving_requests(args)
    progress = {} if progress is None else progress
    batch = 0
    limit = 1 if args.fail == 'redis-after-first' else min(args.batch_size, 1_000_000)
    while True:
        records = source.consume(num_messages=limit, timeout=0.05)
        if not records:
            continue
        received = now_ms()
        events = []
        session_rows = []
        lifecycle_records = []
        positions = {}
        for record in records:
            if record.error() is not None:
                raise KafkaException(record.error())
            partition, offset = record.partition(), record.offset()
            payload = json.loads(record.value())
            lifecycle_records.append(payload)
            if payload['run_id'] != args.run_id or payload['origin_partition'] != partition:
                raise ValueError('Refined record belongs to a different run or partition')
            if payload['status'] not in ('accepted', 'duplicate', 'late', INVALID):
                raise ValueError('Invalid refined decision')
            if not in_recovery_snapshot(recovery, partition, offset,
                                        payload['origin_partition'], payload['origin_offset']):
                event = SimpleNamespace(**payload, refined_offset=offset, refined_broker_ms=record.timestamp()[1])
                if event.status in ('accepted', 'late', 'duplicate'):
                    session_rows.append(event)
                if event.status == 'accepted':
                    events.append(event)
            positions[str(partition)] = offset + 1
        decoded = now_ms()
        profile = []

        def emit(event, lookup, computed, acked):
            if acked >= event.origin_broker_ms > 0:
                apply_delay.observe((acked - event.origin_broker_ms) / 1000.0)
            print('DATA06_LATENCY ' + json.dumps([
                event.origin_broker_ms, event.decision_ms, event.refined_broker_ms, acked]), flush=True)
            if args.benchmark_progress:
                profile.append([event.refined_broker_ms, received, decoded, lookup, computed, acked])
            applied_positions.append([event.origin_partition, event.origin_offset, event.origin_broker_ms, acked])

        applied_positions = []
        times = defaultdict(list)
        prefetch = True
        t0 = perf_counter()
        def apply_pending():
            return apply_replay_groups(client, apply, args.run_id, events, emit, requests, prefetch, times)

        applied, skipped = run_after_redis_recovery(client, apply_pending,
            replay_run_id=None if getattr(args, 'live_action_clock', False) else args.run_id)
        t1 = perf_counter()
        if args.fail == 'redis-after-first' and applied:
            event = events[0]
            print('INJECTED_REDIS_AFTER_WRITE ' + json.dumps({
                'partition': event.origin_partition, 'offset': event.refined_offset,
                'applied': applied, 'positions': positions,
            }), flush=True)
            os._exit(91)
        run_after_redis_recovery(client,
            lambda: record_session_positions(client, args.run_id, session_rows,
                                             args.session_safety_ttl_seconds or DEFAULT_SAFETY_TTL_SECONDS),
            replay_run_id=None if getattr(args, 'live_action_clock', False) else args.run_id)
        t2 = perf_counter()
        def finish_lifecycle():
            retain_sessions(client, args.run_id, session_rows)
            applied_boundary(client, args.run_id, lifecycle_records)
            boundaries = {json.dumps(row['session_cleanup_boundary'], sort_keys=True)
                          for row in lifecycle_records if row.get('session_cleanup_boundary')}
            for value in sorted(boundaries):
                cleanup_sessions(client, args.run_id, json.loads(value))
        run_after_redis_recovery(client, finish_lifecycle,
            replay_run_id=None if getattr(args, 'live_action_clock', False) else args.run_id)
        t3 = perf_counter()
        commit(positions)
        t4 = perf_counter()
        if args.benchmark_progress:
            print('RC_COST ' + json.dumps(dict(at=now_ms(), batch=batch, grouped=prefetch,
                  applied=applied, skipped=skipped, positions=positions, parts=timings(times),
                  wall=[round(1000*(b-a),2) for a,b in ((t0,t1),(t1,t2),(t2,t3),(t3,t4))])), flush=True)
        progress.update(positions)
        committed = now_ms()
        if args.benchmark_progress:
            print('DATA07_SPLIT ' + json.dumps({'stage': 'redis', 'batch': batch, 'committed_ms': committed,
                  'trigger_ms': committed - received, 'end_offsets': {args.refined_topic: progress}}), flush=True)
            if profile:
                print('DATA06_REDIS_PROFILE ' + json.dumps({'batch': batch, 'points': profile}), flush=True)
                print('DATA06_REDIS_APPLIED ' + json.dumps(applied_positions), flush=True)
        print('DATA06_REDIS ' + json.dumps({'batch': batch, 'applied': applied, 'skipped': skipped}), flush=True)
        batch += 1
