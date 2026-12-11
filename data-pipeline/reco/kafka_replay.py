"""Transactional replay delivery and a Kafka-owned, committed source cursor.

The action and progress topics must be provisioned beforehand. Aborted attempts
are invisible to read_committed readers; a replacement producer fences the old
instance before reading the last committed cursor. No local disk is authoritative.
"""
import hashlib
import json
import math
import time
from contextlib import nullcontext
from pathlib import Path

from data06 import event_schema as fields


def source_position(event):
    source = event.get('source_file') or event.get(fields.SOURCE_FILE)
    row = event.get('source_row')
    if row is None:
        row = event.get(fields.SOURCE_ROW)
    return [event[fields.EVENT_TIME], source, row]


def source_digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


class DurableReplaySink:
    blocking = True

    def __init__(self, args, *, producer=None, restored=None, sleep=time.sleep, logger=None):
        from confluent_kafka import Producer
        self.args, self.sleep = args, sleep
        self.log = logger or (lambda value: None)
        self.clock = None
        self.pending = []
        self.key = args.replay_run_id or args.kafka_progress_key
        if not self.key or args.kafka_progress_topic == args.kafka_topic:
            raise ValueError('Durable replay needs its own progress topic and execution key')
        if args.kafka_in_flight < 1:
            raise ValueError('Kafka in-flight queue must be positive')
        for name in ('kafka_delivery_timeout_ms', 'kafka_request_timeout_ms', 'kafka_retry_backoff_seconds'):
            value = getattr(args, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(name + ' must be positive')
        if args.kafka_delivery_timeout_ms < args.kafka_request_timeout_ms:
            raise ValueError('Delivery timeout must cover the request timeout')
        self.contract = dict(version=1, source_sha256=source_digest(args.source),
            action_topic=args.kafka_topic, progress_topic=args.kafka_progress_topic,
            execution_key=self.key, user_key=args.kafka_user_key, speed=float(args.speed),
            start=args.start.isoformat() if args.start else None,
            end=args.end.isoformat() if args.end else None, max_events=args.max_events,
            decision_id_retention_seconds=args.decision_id_retention_seconds)
        txid = 'team5-replay-' + hashlib.sha256(
            (args.kafka_progress_topic + '\0' + self.key).encode()).hexdigest()[:40]
        self.producer = producer or Producer({
            'bootstrap.servers': args.kafka_bootstrap, 'acks': 'all', 'enable.idempotence': True,
            'transactional.id': txid, 'transaction.timeout.ms': max(180000, args.kafka_delivery_timeout_ms * 2),
            'partitioner': 'murmur2_random', 'linger.ms': 5,
            'delivery.timeout.ms': args.kafka_delivery_timeout_ms,
            'request.timeout.ms': args.kafka_request_timeout_ms})
        self._retry_control(lambda: self.producer.init_transactions(10), 'initialize')
        self.progress = restored if restored is not None else self._read_progress()
        if self.progress is None:
            self.progress = dict(contract=self.contract, cursor=None, count=0, positions={}, completed=False)
        if self.progress.get('contract') != self.contract:
            raise ValueError('Replay source/range/speed/topic changed; use a new execution key')
        if type(self.progress.get('count')) is not int or self.progress['count'] < 0:
            raise ValueError('Invalid committed replay count')
        if (type(self.progress.get('completed')) is not bool
                or not isinstance(self.progress.get('positions'), dict)
                or any(not str(k).isdigit() or type(v) is not int or v < 0
                       for k, v in self.progress['positions'].items())):
            raise ValueError('Invalid committed replay positions')
        cursor = self.progress.get('cursor')
        if (cursor is None) != (self.progress['count'] == 0):
            raise ValueError('Committed source cursor and count disagree')
        if cursor is not None:
            from reco.replay_parquet import utc_time
            if (not isinstance(cursor, list) or len(cursor) != 3 or not isinstance(cursor[1], str)
                    or type(cursor[2]) is not int or cursor[2] < 0):
                raise ValueError('Invalid committed source cursor')
            utc_time(cursor[0])
        self.log(dict(stage='replay_cursor_loaded', count=self.progress['count'],
                      cursor=self.progress['cursor'], completed=self.progress['completed']))

    def _read_progress(self):
        from contextlib import closing
        from data06.tool_kafka import open_consumer, topic_bounds, snapshot_records
        with closing(open_consumer(self.args.kafka_bootstrap, committed=True)) as client:
            bounds = topic_bounds(client, self.args.kafka_progress_topic, timeout=15)
            if set(bounds) != {'0'}:
                raise ValueError('Replay progress topic must have exactly one partition')
            beginning, end = bounds['0']
            window = 256
            while True:
                start = max(beginning, end - window)
                latest = None
                for row in snapshot_records(client, self.args.kafka_progress_topic,
                                            {'0': [start, end]}, timeout=30):
                    if row.key() == self.key.encode() and row.value() is not None:
                        latest = json.loads(row.value())
                if latest is not None or start == beginning:
                    return latest
                window *= 8

    def _retry_control(self, operation, stage):
        from confluent_kafka import KafkaException, KafkaError
        while True:
            try:
                return operation()
            except KafkaException as exc:
                error = exc.args[0]
                if error.fatal() or not error.retriable():
                    raise
                self.log(dict(stage='replay_transport_retry', operation=stage, error=str(error)))
                self.sleep(self.args.kafka_retry_backoff_seconds)

    def __call__(self, event):
        self.pending.append(event)
        if len(self.pending) >= self.args.kafka_in_flight:
            self.flush()

    def positions(self):
        self.flush()
        return dict(self.progress['positions'])

    def flush(self, *, completed=False):
        from confluent_kafka import KafkaException, KafkaError
        if not self.pending and (not completed or self.progress['completed']):
            return
        events = list(self.pending)
        context = self.clock.transport_hold() if self.clock is not None else nullcontext()
        with context:
            while True:
                errors, offsets = [], dict(self.progress['positions'])
                def delivered(error, message):
                    if error is not None:
                        errors.append(error)
                    else:
                        p = str(message.partition())
                        offsets[p] = max(offsets.get(p, 0), message.offset() + 1)
                self.producer.begin_transaction()
                try:
                    for event in events:
                        key = str(event[fields.USER_ID]) if self.args.kafka_user_key else event[fields.EVENT_ID]
                        while True:
                            try:
                                self.producer.produce(self.args.kafka_topic, key=key.encode(),
                                    partition=-1 if self.args.kafka_user_key else 0,
                                    value=json.dumps(event, ensure_ascii=False).encode(), on_delivery=delivered)
                                break
                            except BufferError:
                                self.producer.poll(.1)
                    if self.producer.flush(self.args.kafka_delivery_timeout_ms / 1000 + 5):
                        raise TimeoutError('Pending action deliveries after timeout')
                    if errors:
                        raise KafkaException(errors[0])
                    following = dict(contract=self.contract,
                        cursor=source_position(events[-1]) if events else self.progress['cursor'],
                        count=self.progress['count'] + len(events), positions=offsets, completed=completed)
                    self.producer.produce(self.args.kafka_progress_topic, partition=0,
                        key=self.key.encode(), value=json.dumps(following, sort_keys=True).encode())
                    # Retriable commit timeouts have an ambiguous outcome: retry
                    # COMMIT itself, never start a second transaction for the batch.
                    self._retry_control(lambda: self.producer.commit_transaction(10), 'commit')
                except (KafkaException, TimeoutError) as exc:
                    if isinstance(exc, KafkaException) and exc.args[0].fatal():
                        raise
                    # Invalid/auth/config errors must not loop forever.
                    if isinstance(exc, KafkaException):
                        error = exc.args[0]
                        transient = error.retriable() or error.txn_requires_abort() or error.code() in (
                            KafkaError._MSG_TIMED_OUT, KafkaError._TIMED_OUT, KafkaError._TRANSPORT,
                            KafkaError._ALL_BROKERS_DOWN, KafkaError.REQUEST_TIMED_OUT,
                            KafkaError.NOT_ENOUGH_REPLICAS, KafkaError.NOT_ENOUGH_REPLICAS_AFTER_APPEND)
                        if not transient:
                            raise
                    self.log(dict(stage='replay_transport_retry', operation='abort-and-retry',
                                  error=str(exc), events=len(events), committed_count=self.progress['count']))
                    self._retry_control(lambda: self.producer.abort_transaction(10), 'abort')
                    self.sleep(self.args.kafka_retry_backoff_seconds)
                    continue
                self.progress = following
                self.pending.clear()
                self.log(dict(stage='replay_transaction_committed', count=following['count'],
                              cursor=following['cursor'], completed=completed))
                return


def replay_reliably(args, clock_url, run_id, clock_requested):
    from reco.replay_parquet import replay, log
    from data06.redis_connection import connect_redis
    from reco.replay_status import RedisReplayStatus
    sink = DurableReplaySink(args, logger=log)
    if sink.progress['completed']:
        log(dict(stage='kafka_acknowledged', emitted=sink.progress['count'], already_completed=True))
        return sink.progress['count']
    status = None
    try:
        if clock_requested:
            client = connect_redis(clock_url, db=0, decode_responses=True, socket_timeout=5)
            status = RedisReplayStatus(client, run_id, sink.positions,
                remote_resume=args.remote_control, behavior_topic=args.kafka_topic,
                no_day_pause=args.no_day_pause, operator_control=args.operator_control,
                durable_progress=sink.progress)
        count = replay(args.source, None, args.speed, args.max_events, args.start, args.end,
            args.interactive, sink=sink, decision_id_retention_seconds=args.decision_id_retention_seconds,
            redis_status=status, resume_cursor=sink.progress['cursor'], initial_count=sink.progress['count'])
        completed = sink.replay_end_reason != 'stopped'
        sink.flush(completed=completed)
        log(dict(stage='kafka_acknowledged', emitted=count, completed=completed,
                 durable_progress_topic=args.kafka_progress_topic))
        return count
    finally:
        if status is not None:
            status.client.close()
