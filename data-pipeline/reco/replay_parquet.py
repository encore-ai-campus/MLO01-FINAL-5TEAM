"""Replay events from a sorted Parquet file using a controllable event-time clock."""
import argparse
import json
import os
import re
import sys
import threading
from collections import deque
from contextlib import ExitStack, nullcontext, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data06 import event_schema as fields
from data06.replay_policy import DEFAULT_RETENTION_SECONDS, validate_replay_speed


class ReplayClock:
    def __init__(self, start, speed, now=monotonic, *, decision_id_retention_seconds=None):
        self.now = now
        self.changed = threading.Condition()
        self.event_anchor = start
        self.wall_anchor = now()
        self.decision_id_retention_seconds = decision_id_retention_seconds
        self.speed = validate_replay_speed(speed, self.decision_id_retention_seconds)
        self.paused = False
        self.transport_blocked = False
        self.stopped = False
        self.batch_wait = False
        self.batch_recorded = False
        self.remote_batch_control = False
        self.ceiling = None

    def _position(self, now):
        position = (self.event_anchor if self.paused or self.batch_wait or self.transport_blocked else
                    self.event_anchor + (now - self.wall_anchor) * self.speed)
        return min(position, self.ceiling) if self.ceiling is not None else position

    def _reanchor(self):
        now = self.now()
        self.event_anchor = self._position(now)
        self.wall_anchor = now

    def set_speed(self, speed):
        speed = validate_replay_speed(speed, self.decision_id_retention_seconds)
        with self.changed:
            self._reanchor()
            self.speed = speed
            self.changed.notify_all()

    def set_paused(self, paused):
        with self.changed:
            if self.batch_wait and not paused:
                if self.remote_batch_control:
                    raise ValueError('Daily batch wait requires its remote boundary signal')
                if not self.batch_recorded:
                    return
                self.batch_wait = False
                self.wall_anchor = self.now()
                self.changed.notify_all()
            if paused != self.paused:
                self._reanchor()
                self.paused = paused
                self.changed.notify_all()

    def stop(self):
        with self.changed:
            if not self.stopped:
                self._reanchor()
                self.paused = True
            self.stopped = True
            self.changed.notify_all()

    def status(self):
        with self.changed:
            return {'replay_time': datetime.fromtimestamp(self._position(self.now()), timezone.utc).isoformat(),
                    'speed': self.speed, 'paused': self.paused, 'stopped': self.stopped}

    @contextmanager
    def transport_hold(self):
        # Keep the heartbeat/lease thread runnable during a slow Kafka request.
        with self.changed:
            self._reanchor()
            self.transport_blocked = True
        try:
            yield
        finally:
            with self.changed:
                self.wall_anchor = self.now()
                self.transport_blocked = False
                self.changed.notify_all()

    def emit_at(self, event_time, emit, *, blocking_sink=False):
        with self.changed:
            while not self.stopped:
                if self.paused or self.batch_wait:
                    self.changed.wait()
                    continue
                remaining = (event_time - self._position(self.now())) / self.speed
                if remaining <= 0:
                    if blocking_sink:
                        break
                    emit()
                    return True
                self.changed.wait(timeout=min(remaining, 60))
            else:
                return False
        # Network waits must not hold the replay-clock lock for 30+ seconds.
        emit()
        return True

    def day_limit(self, boundary):
        with self.changed:
            self.ceiling = boundary

    def wait_at_boundary(self, boundary, next_boundary, *, pause=True):
        def hold():
            if pause:
                self.batch_wait = True
                self.batch_recorded = False
                self.event_anchor = boundary
                self.wall_anchor = self.now()
            self.ceiling = next_boundary

        return self.emit_at(boundary, hold)

    def allow_batch_resume(self):
        with self.changed:
            self.batch_recorded = True

    def resume_daily_batch(self):
        with self.changed:
            if self.stopped or not self.batch_wait or not self.batch_recorded:
                return False
            self.batch_wait = False
            self.wall_anchor = self.now()
            self.changed.notify_all()
            return True

    def wait_for_batch_resume(self):
        with self.changed:
            self.changed.wait_for(lambda: self.stopped or not self.batch_wait)


def events_in_order(source):
    import pyarrow.parquet as pq

    previous = None
    for batch in pq.ParquetFile(source).iter_batches(batch_size=8192):
        for event in batch.to_pylist():
            if 'source_file' in event:
                event[fields.SOURCE_FILE] = event['source_file']
            if 'source_row' in event:
                event[fields.SOURCE_ROW] = event['source_row']
            if fields.EVENT_TIME not in event:
                event[fields.EVENT_TIME] = event.get('occurred_at', event.get('event_time_utc'))
            event_time = event[fields.EVENT_TIME]
            sequence = event[fields.SOURCE_ROW]
            if event_time is None or sequence is None or not event[fields.SOURCE_FILE]:
                raise ValueError(f"Missing replay order fields at {event[fields.EVENT_ID]}")
            key = (event_time, event[fields.SOURCE_FILE], sequence)
            if previous is not None and key <= previous:
                raise ValueError(f"Events are out of order or repeated at {event[fields.EVENT_ID]}")
            previous = key
            yield event


def log(message):
    print(json.dumps(message, ensure_ascii=False), file=sys.stderr, flush=True)


def control_from_stdin(clock, commands):
    for line in commands:
        parts = line.split()
        if not parts:
            continue
        try:
            command = parts[0].lower()
            if command == 'speed' and len(parts) == 2:
                clock.set_speed(float(parts[1]))
            elif command == 'pause' and len(parts) == 1:
                clock.set_paused(True)
            elif command == 'resume' and len(parts) == 1:
                clock.set_paused(False)
            elif command == 'quit' and len(parts) == 1:
                clock.stop()
            elif command != 'status' or len(parts) != 1:
                raise ValueError('Commands: speed <number>, pause, resume, status, quit')
            log({'command': command, **clock.status()})
            if command == 'quit':
                return
        except ValueError as error:
            log({'error': str(error)})
    clock.stop()


def replay(source, output, speed, max_events=None, start=None, end=None, interactive=False, *, sink=None,
           decision_id_retention_seconds=None, redis_status=None, resume_cursor=None, initial_count=0):
    from reco.replay_status import DAY_SECONDS
    speed = validate_replay_speed(speed, decision_id_retention_seconds)
    if max_events is not None and max_events < 1:
        raise ValueError('Max events must be positive')
    if start is not None and end is not None and start >= end:
        raise ValueError('Start must be earlier than end')
    if (output is None) == (sink is None):
        raise ValueError('Choose exactly one output or event sink')
    clock = None
    count = initial_count
    end_reason = 'max_events' if max_events is not None and initial_count >= max_events else 'source_exhausted'
    restored = None
    if redis_status is not None:
        redis_status.assert_run_available()
    if redis_status is not None and getattr(redis_status, 'remote_resume', False):
        restored = redis_status.prepare_remote_replay(source, speed, start, end)
    restored_at = utc_time(restored['boundary_time_utc']).timestamp() if restored else None
    cursor_at = utc_time(resume_cursor[0]).timestamp() if resume_cursor else None
    output_context = Path(output).open('x', encoding='utf-8', newline='\n') if output is not None else nullcontext()
    with ExitStack() as stack:
        stream = stack.enter_context(output_context)
        def initialize_clock(at):
            nonlocal clock, boundary
            clock = ReplayClock(at, speed, decision_id_retention_seconds=decision_id_retention_seconds)
            if getattr(sink, 'blocking', False):
                sink.clock = clock
            if redis_status is not None:
                boundary = (int(at) // DAY_SECONDS + 1) * DAY_SECONDS
                clock.day_limit(boundary)
                redis_status.last_event_time = resume_cursor[0] if resume_cursor else None
                redis_status.emitted = count
                if getattr(sink, 'blocking', False):
                    with clock.transport_hold():
                        redis_status.start(clock)
                else:
                    redis_status.start(clock)
                stack.callback(redis_status.close)
                if restored is not None:
                    clock.wait_at_boundary(restored_at, boundary)
                    redis_status.wait_remote_boundary(restored)
            log({'stage': 'started', **clock.status()})
            if interactive:
                threading.Thread(target=control_from_stdin, args=(clock, sys.stdin), daemon=True).start()
        boundary = None
        if cursor_at is not None:
            initialize_clock(restored_at if restored_at is not None else cursor_at)
        for event in events_in_order(source):
            event_time = event[fields.EVENT_TIME]
            if resume_cursor is not None:
                from reco.kafka_replay import source_position
                position = source_position({**event, fields.EVENT_TIME: event_time.isoformat()})
                if (event_time.timestamp(), position[1], position[2]) <= (cursor_at, resume_cursor[1], resume_cursor[2]):
                    continue
            if restored_at is not None and event_time.timestamp() < restored_at:
                continue
            if start is not None and event_time < start:
                continue
            if max_events is not None and count >= max_events:
                end_reason = 'max_events'
                break
            if end is not None and event_time >= end:
                end_reason = 'end_limit'
                break
            if clock is None:
                initialize_clock(restored_at if restored_at is not None else event_time.timestamp())
            if redis_status is not None:
                while event_time.timestamp() >= boundary and clock.wait_at_boundary(
                        boundary, boundary + DAY_SECONDS, pause=not getattr(redis_status, 'no_day_pause', False)):
                    redis_status.at_boundary(boundary)
                    boundary += DAY_SECONDS
            row = {**event, fields.EVENT_TIME: event_time.isoformat()}

            def emit():
                if sink is None:
                    stream.write(json.dumps(row, ensure_ascii=False) + '\n')
                    stream.flush()
                else:
                    sink(row)

            emitted = (clock.emit_at(event_time.timestamp(), emit, blocking_sink=True)
                       if getattr(sink, 'blocking', False) else clock.emit_at(event_time.timestamp(), emit))
            if not emitted:
                end_reason = 'stopped'
                break
            count += 1
            if redis_status is not None:
                redis_status.last_event_time = event_time.isoformat().replace('+00:00', 'Z')
                redis_status.emitted = count
            if max_events is not None and count >= max_events:
                end_reason = 'max_events'
                break
        if sink is not None and getattr(sink, 'blocking', False):
            sink.flush()
        if redis_status is not None and clock is not None and count and not clock.stopped:
            final_boundary = (int(utc_time(redis_status.last_event_time).timestamp()) // DAY_SECONDS + 1) * DAY_SECONDS
            redis_status.record_final(final_boundary, end_reason, end)
    if sink is not None and getattr(sink, 'blocking', False):
        sink.replay_end_reason = end_reason
    log({'stage': 'finished', 'emitted': count, **(clock.status() if clock else {})})
    return count


def utc_time(value):
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError('Use a timezone-aware ISO timestamp')
    return parsed.astimezone(timezone.utc)


def validate_replay_runtime_options(args):
    """Validate direct CLI/API calls before creating Kafka/Redis clients."""
    remote = getattr(args, 'remote_control', False)
    continuous = getattr(args, 'no_day_pause', False)
    operator = getattr(args, 'operator_control', False)
    if remote and continuous:
        raise ValueError('Choose --no-day-pause or --remote-control')
    run_id = getattr(args, 'replay_run_id', None)
    explicit_clock_url = (getattr(args, 'redis_clock_url', None) or
                          os.getenv('REPLAY_REDIS_CLOCK_URL') or '').strip()
    sentinels = os.getenv('DATA06_REDIS_SENTINELS', '').strip()
    master = os.getenv('DATA06_REDIS_SENTINEL_MASTER', '').strip()
    clock_requested = bool(remote or continuous or operator or run_id or explicit_clock_url)
    url = explicit_clock_url or (os.getenv('DATA06_REDIS_URL', '').strip() if clock_requested else '')
    if clock_requested:
        if not isinstance(run_id, str) or not re.fullmatch('[a-z0-9-]+', run_id) or run_id == 'current':
            raise ValueError('Replay clock modes require a valid --replay-run-id')
        if bool(sentinels) != bool(master):
            raise ValueError('Redis Sentinel requires both endpoints and master name')
        if not url and not (sentinels and master):
            raise ValueError('Replay clock modes require an explicit Redis URL or complete Sentinel configuration')
        if not (getattr(args, 'interactive', False) or remote or continuous):
            raise ValueError('Redis replay clock requires interactive, remote-control or no-day-pause mode')
    if operator and not (remote or continuous):
        raise ValueError('Operator control requires a Redis-clock replay mode')
    if remote and getattr(args, 'interactive', False):
        raise ValueError('Remote control cannot use --interactive')
    return url or None, run_id, clock_requested


def replay_to_kafka(args):
    clock_url, run_id, clock_requested = validate_replay_runtime_options(args)
    if getattr(args, 'kafka_progress_topic', None):
        from reco.kafka_replay import replay_reliably
        return replay_reliably(args, clock_url, run_id, clock_requested)
    from confluent_kafka import KafkaException, Producer

    retention = getattr(args, 'decision_id_retention_seconds', None)
    validate_replay_speed(args.speed, retention)
    if args.kafka_in_flight < 1:
        raise ValueError('Kafka in-flight queue must be positive')
    producer = None
    pending = deque()
    acknowledged_positions = {}
    redis_status = None

    def await_delivery():
        result = pending.popleft()
        while not result:
            producer.poll(.2)
        if result[0] is not None:
            raise KafkaException(result[0])

    def send(event):
        # Match Java/Spark's keyed partitioner so changing clients does not move previously routed users.
        user_key = getattr(args, 'kafka_user_key', False)
        key = str(event[fields.USER_ID]) if user_key else event[fields.EVENT_ID]
        result = []
        def delivered(error, message):
            if error is None:
                partition = str(message.partition())
                acknowledged_positions[partition] = max(acknowledged_positions.get(partition, 0), message.offset() + 1)
            result.append(error)
        producer.produce(args.kafka_topic, key=key.encode('utf-8'), partition=-1 if user_key else 0,
                         value=json.dumps(event, ensure_ascii=False).encode('utf-8'),
                         on_delivery=delivered)
        pending.append(result)
        if len(pending) >= args.kafka_in_flight:
            await_delivery()

    remote_resume = getattr(args, 'remote_control', False)
    no_day_pause = getattr(args, 'no_day_pause', False)
    if clock_requested:
        from data06.redis_connection import connect_redis
        from data06.tool_kafka import open_consumer, topic_bounds
        from reco.replay_status import RedisReplayStatus

        def positions():
            while pending:
                await_delivery()
            return dict(acknowledged_positions)

        client = connect_redis(clock_url, db=0, decode_responses=True, socket_timeout=5)
        if int(client.connection_pool.connection_kwargs.get('db', 0)) != 0:
            client.close()
            raise ValueError('Replay clock requires Redis logical DB 0')
        try:
            redis_status = RedisReplayStatus(client, run_id, positions,
                                            remote_resume=remote_resume, behavior_topic=args.kafka_topic,
                                            no_day_pause=no_day_pause,
                                            operator_control=getattr(args, 'operator_control', False))
            redis_status.assert_run_available()
            consumer = open_consumer(args.kafka_bootstrap)
            try:
                acknowledged_positions.update({str(partition): end for partition, (_, end) in
                                               topic_bounds(consumer, args.kafka_topic).items()})
            finally:
                consumer.close()
        except BaseException:
            client.close()
            raise
    try:
        producer = Producer({'bootstrap.servers': args.kafka_bootstrap, 'acks': 'all', 'enable.idempotence': True,
                             'partitioner': 'murmur2_random',
                             'linger.ms': 5 if args.kafka_in_flight > 1 else 0,
                             'delivery.timeout.ms': getattr(args, 'kafka_delivery_timeout_ms', 120000)})
        count = replay(args.source, None, args.speed, args.max_events, args.start, args.end,
                       args.interactive, sink=send, decision_id_retention_seconds=retention,
                       redis_status=redis_status)
        while pending:
            await_delivery()
        log({'stage': 'kafka_acknowledged', 'emitted': count})
        return count
    finally:
        if producer is not None:
            producer.flush(30)
        if redis_status is not None:
            redis_status.client.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    destination = parser.add_mutually_exclusive_group(required=True)
    destination.add_argument('--output', type=Path)
    destination.add_argument('--kafka-bootstrap')
    parser.add_argument('--kafka-topic')
    parser.add_argument('--kafka-in-flight', type=int, default=1)
    parser.add_argument('--kafka-progress-topic', default=os.getenv('DATA06_REPLAY_PROGRESS_TOPIC'),
                        help='Dedicated, one-partition compacted topic for transactional source cursor')
    parser.add_argument('--kafka-progress-key', help='Execution key for replay without a Redis clock')
    parser.add_argument('--kafka-delivery-timeout-ms', type=int,
                        default=int(os.getenv('DATA06_REPLAY_DELIVERY_TIMEOUT_MS', '120000')))
    parser.add_argument('--kafka-request-timeout-ms', type=int, default=30000)
    parser.add_argument('--kafka-retry-backoff-seconds', type=float, default=2)
    parser.add_argument('--kafka-user-key', action='store_true', help='Partition action events by user ID')
    configured_speed = os.getenv('DATA06_REPLAY_SPEED')
    parser.add_argument('--speed', type=float, default=configured_speed or '1.0')
    parser.add_argument('--decision-id-retention-seconds', type=int,
                        default=os.getenv('DATA06_DECISION_ID_RETENTION_SECONDS',
                                          str(DEFAULT_RETENTION_SECONDS) if configured_speed is not None else None),
                        help='Use the same replay-clock retention as the Spark decision worker')
    parser.add_argument('--max-events', type=int)
    parser.add_argument('--start', type=utc_time)
    parser.add_argument('--end', type=utc_time)
    parser.add_argument('--interactive', action='store_true')
    parser.add_argument('--operator-control', action='store_true',
                        help='Allow durable run-scoped Redis operator pause/resume commands')
    parser.add_argument('--remote-control', action='store_true',
                        default=os.getenv('DATA06_REPLAY_REMOTE_CONTROL', '0') == '1',
                        help='Allow operator resume at daily boundaries without waiting for batch jobs')
    parser.add_argument('--no-day-pause', action='store_true',
                        default=os.getenv('DATA06_REPLAY_NO_DAY_PAUSE', '0') == '1',
                        help='Record daily cutoffs without stopping the replay clock')
    parser.add_argument('--redis-clock-url', default=os.getenv('REPLAY_REDIS_CLOCK_URL'))
    parser.add_argument('--replay-run-id', default=os.getenv('REPLAY_RUN_ID'))
    args = parser.parse_args()
    if (args.remote_control or args.no_day_pause) and not args.kafka_bootstrap:
        parser.error('Remote control/continuous boundaries require Kafka output and the Redis replay clock')
    try:
        validate_replay_speed(args.speed, args.decision_id_retention_seconds)
    except ValueError as error:
        parser.error(str(error))
    if args.kafka_bootstrap:
        if not args.kafka_topic:
            parser.error('--kafka-bootstrap requires --kafka-topic')
        try:
            validate_replay_runtime_options(args)
        except ValueError as error:
            parser.error(str(error))
        replay_to_kafka(args)
    else:
        replay(args.source, args.output, args.speed, args.max_events, args.start, args.end, args.interactive,
               decision_id_retention_seconds=args.decision_id_retention_seconds)
