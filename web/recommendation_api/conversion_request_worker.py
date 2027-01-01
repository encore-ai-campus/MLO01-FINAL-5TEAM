"""Deliver conversion requests; commit only each partition's completed prefix.

The consumer and producer callbacks belong to the main thread. HTTP calls run in
a bounded thread pool. Kafka retains unfinished work across crashes/rebalances.
"""

import argparse
from collections import Counter, OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import signal
import socket
from threading import Event, Lock, Thread, local
from time import monotonic, time
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from confluent_kafka import Consumer, KafkaError, KafkaException, Producer, TopicPartition


LOGGER = logging.getLogger('conversion_request_worker')
PREFIX = 'rec_conversion_request_'
_TCP_QUICKACK = getattr(socket, 'TCP_QUICKACK', None)
DRAIN_DIR = Path('/tmp/team5-worker-drain')


class Metrics:
    def __init__(self):
        self.lock = Lock()
        self.counters = Counter({name: 0 for name in (
            'received_total', 'stored_total', 'invalid_input_total', 'retries_total',
            'failed_total', 'failed_publish_errors_total', 'input_conflicts_total',
            'commit_errors_total', 'rebalances_total', 'configuration_errors_total',
        )})
        self.gauges = {}
        self.last_event_timestamps = {
            'last_failure_timestamp_seconds': 0.0,
            'last_input_conflict_timestamp_seconds': 0.0,
        }

    def increment(self, name):
        with self.lock:
            self.counters[name] += 1
            # Export the event time so a first scrape after the error can alert.
            if name == 'failed_total':
                self.last_event_timestamps['last_failure_timestamp_seconds'] = time()
            elif name == 'input_conflicts_total':
                self.last_event_timestamps['last_input_conflict_timestamp_seconds'] = time()

    def snapshot(self, gauges):
        with self.lock:
            self.gauges = gauges

    def render(self):
        with self.lock:
            lines = []
            for name, value in sorted(self.counters.items()):
                lines.extend((f'# TYPE {PREFIX}{name} counter', f'{PREFIX}{name} {value}'))
            for name, value in sorted(self.last_event_timestamps.items()):
                lines.extend((f'# TYPE {PREFIX}{name} gauge', f'{PREFIX}{name} {value}'))
            for name, values in sorted(self.gauges.items()):
                lines.append(f'# TYPE {PREFIX}{name} gauge')
                for partition, value in sorted(values.items()):
                    label = '' if partition is None else f'{{partition="{partition}"}}'
                    lines.append(f'{PREFIX}{name}{label} {value}')
            return ('\n'.join(lines) + '\n').encode()

    def serve(self, host, port):
        metrics = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != '/metrics':
                    self.send_error(404)
                    return
                body = metrics.render()
                self.send_response(200)
                self.send_header('Content-Type', 'text/plain; version=0.0.4; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer((host, port), Handler)
        Thread(target=server.serve_forever, name='conversion-metrics', daemon=True).start()
        return server


@dataclass(frozen=True)
class ApiResult:
    outcome: str
    reason: str = ''
    http_status: int = 0
    conflict: bool = False
    invalid_input: bool = False


def reject_constant(value):
    raise ValueError('Non-finite JSON number')


class ConversionApiClient:
    def __init__(self, url, token, timeout):
        parsed = urlsplit(url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError('Use an HTTP(S) API URL without credentials, query or fragment')
        if not token or any(char.isspace() for char in token):
            raise ValueError('The internal token must be nonempty and contain no whitespace')
        self.connection = HTTPSConnection if parsed.scheme == 'https' else HTTPConnection
        self.host, self.port = parsed.hostname, parsed.port
        self.path = parsed.path.rstrip('/') or '/internal/conversion-predictions'
        self.token, self.timeout = token, timeout
        self._local = local()
        self._conn_lock = Lock()
        self._connections = set()

    def _get_connection(self):
        conn = getattr(self._local, 'conn', None)
        if conn is not None:
            return conn, True
        conn = self.connection(self.host, self.port, timeout=self.timeout)
        with self._conn_lock:
            self._connections.add(conn)
        self._local.conn = conn
        return conn, False

    def _discard_connection(self, conn):
        if getattr(self._local, 'conn', None) is conn:
            self._local.conn = None
        with self._conn_lock:
            self._connections.discard(conn)
        try:
            conn.close()
        except OSError:
            pass

    def close(self):
        with self._conn_lock:
            connections = list(self._connections)
            self._connections.clear()
        for conn in connections:
            try:
                conn.close()
            except OSError:
                pass
        if hasattr(self._local, 'conn'):
            self._local.conn = None

    def _configure_socket(self, conn):
        if conn.sock is not None:
            try:
                conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

    def _quickack(self, conn):
        if _TCP_QUICKACK is not None and conn.sock is not None:
            try:
                conn.sock.setsockopt(socket.IPPROTO_TCP, _TCP_QUICKACK, 1)
            except OSError:
                pass

    def _send_once(self, conn, value, headers):
        if conn.sock is None:
            conn.connect()
            self._configure_socket(conn)
        self._quickack(conn)
        conn.request('POST', self.path, body=value, headers=headers)
        self._quickack(conn)
        response = conn.getresponse()
        self._quickack(conn)
        raw = response.read(65537)
        return response, raw

    def predict(self, value, request_id):
        # Keep the original bytes for every retry. Never rebuild inputs from Redis.
        try:
            body = json.loads(value.decode('utf-8'), parse_constant=reject_constant)
            if not isinstance(body, dict):
                raise ValueError('Expected an object')
        except (AttributeError, UnicodeError, ValueError, RecursionError):
            return ApiResult('failed', 'invalid_json')
        headers = {'Authorization': f'Bearer {self.token}', 'Content-Type': 'application/json',
                   'X-Request-ID': request_id}
        response = None
        raw = b''
        for _ in range(2):
            conn, reused = self._get_connection()
            try:
                response, raw = self._send_once(conn, value, headers)
                if len(raw) > 65536 or response.will_close:
                    self._discard_connection(conn)
                break
            except (OSError, HTTPException):
                self._discard_connection(conn)
                if reused:
                    continue
                return ApiResult('retry', 'request_unavailable')
        try:
            status = response.status
            if status == 422:
                error = json.loads(raw.decode('utf-8'))
                if isinstance(error, dict) and error.get('detail') in (
                        'Invalid prediction request envelope', 'Invalid prediction source identifiers'):
                    return ApiResult('failed', 'invalid_envelope', status)
                return ApiResult('retry', 'unexpected_validation_response', status)
            if status != 200:
                return ApiResult('retry', f'http_{status}', status)
            if len(raw) > 65536:
                return ApiResult('retry', 'invalid_response', status)
            result = json.loads(raw.decode('utf-8'), parse_constant=reject_constant)
            if not isinstance(result, dict) or result.get('status') not in ('ok', 'invalid_input'):
                return ApiResult('retry', 'invalid_response', status)
            if UUID(str(result.get('prediction_id'))).int == 0:
                return ApiResult('retry', 'invalid_response', status)
            conflict = response.getheader('X-Conversion-Input-Conflict')
            if conflict not in ('true', 'false'):
                return ApiResult('retry', 'incompatible_api_response', status)
            return ApiResult('stored', http_status=status,
                             conflict=conflict == 'true',
                             invalid_input=result['status'] == 'invalid_input')
        except (OSError, HTTPException, ValueError, UnicodeError, RecursionError):
            return ApiResult('retry', 'request_unavailable')


@dataclass
class Pending:
    message: object
    request_id: str
    received_at: float = field(default_factory=monotonic)
    attempts: int = 0
    retry_at: float = 0
    future: object = None
    failure: ApiResult | None = None
    delivery_pending: bool = False
    complete: bool = False


@dataclass
class Partition:
    number: int
    committed: int
    pending: OrderedDict = field(default_factory=OrderedDict)
    paused: bool | None = None
    high: int = 0
    lag_available: int = 0
    watermark_at: float = field(default_factory=monotonic)
    rewind: int | None = None

    def completed_offset(self):
        position = self.committed
        # Iterate delivered records, not every integer: Kafka offsets may have gaps.
        for offset, request in self.pending.items():
            if not request.complete:
                break
            position = offset + 1
        return position


class WatermarkReader:
    """Own a non-subscribing consumer on one thread; publish bounded snapshots.

    Partition objects are identity tokens only. The reader never changes worker
    state, and results from an earlier assignment cannot replace current ones.
    """

    def __init__(self, consumer, topic, timeout):
        self.consumer, self.topic, self.timeout = consumer, topic, timeout
        self.lock = Lock()
        self.wake = Event()
        self.stop = Event()
        self.targets = {}
        self.results = {}
        self.thread = Thread(target=self.run, name='conversion-watermarks', daemon=True)

    def set_partitions(self, states):
        with self.lock:
            self.targets = {state.number: state for state in states}
            self.results = {number: result for number, result in self.results.items()
                            if self.targets.get(number) is result[0]}
        self.wake.set()
        # Assignment is reached only after startup succeeds. A metrics bind
        # failure before run() must not leave an orphaned background thread.
        if self.thread.ident is None:
            self.thread.start()

    def snapshot(self):
        with self.lock:
            return dict(self.results)

    @staticmethod
    def _temporary(error):
        if isinstance(error, (TimeoutError, ConnectionError)):
            return True
        if not isinstance(error, KafkaException) or not error.args:
            return False
        detail = error.args[0]
        return isinstance(detail, KafkaError) and (detail.retriable() or detail.code() in (
            KafkaError._TIMED_OUT, KafkaError._TRANSPORT, KafkaError._ALL_BROKERS_DOWN,
            KafkaError.REQUEST_TIMED_OUT,
        ))

    def _sample(self, number, timeout):
        try:
            values = self.consumer.get_watermark_offsets(
                TopicPartition(self.topic, number), timeout=timeout)
            if values is not None and 0 <= values[0] <= values[1]:
                return values, False
            return None, True
        except Exception as error:
            LOGGER.warning('watermark lookup failed partition=%s error=%s',
                           number, type(error).__name__)
            return None, self._temporary(error)

    def lookup(self, number, started_at):
        values, retry = self._sample(number, self.timeout)
        # A full broker timeout leaves no budget. Borrow at most the normal
        # 200 ms pause (50 ms backoff + 150 ms lookup) instead of another 2 s.
        if retry and not self.stop.wait(0.05):
            remaining = started_at + self.timeout - monotonic()
            retry_timeout = min(self.timeout, max(0.15, remaining))
            values, _ = self._sample(number, retry_timeout)
            LOGGER.info('watermark retry partition=%s recovered=%s', number, values is not None)
        if values is None:
            LOGGER.warning('watermark unavailable partition=%s elapsed_ms=%.1f',
                           number, (monotonic() - started_at) * 1000)
        return values

    def run(self):
        cursor = 0
        try:
            while not self.stop.is_set():
                self.wake.clear()
                with self.lock:
                    targets = list(self.targets.items())
                if not targets:
                    self.wake.wait(0.2)
                    continue
                number, state = targets[cursor % len(targets)]
                cursor += 1
                started_at = monotonic()
                values = self.lookup(number, started_at)
                with self.lock:
                    if self.targets.get(number) is state:
                        self.results[number] = (state, values, started_at)
                pause = max(0.2, 1.0 / len(targets))
                overrun = max(0.0, monotonic() - started_at - self.timeout)
                self.wake.wait(max(0.0, pause - overrun))
        finally:
            self.consumer.close()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread.ident is not None:
            self.thread.join()
        else:
            self.consumer.close()


class ConversionRequestWorker:
    def __init__(self, consumer, producer, api, args, *, metrics=None, watermark_consumer=None, drain_dir=None):
        self.consumer, self.producer, self.api, self.args = consumer, producer, api, args
        self.metrics = metrics or Metrics()
        self.partitions = {}
        self.order = deque()
        self.futures = {}
        self.executor = ThreadPoolExecutor(max_workers=args.concurrency, thread_name_prefix='conversion-http')
        self.stop = Event()
        self.drain_dir = drain_dir
        self.interrupted_drain = None
        self.last_commit = self.last_metrics = 0.0
        self.next_watermark = 0.0
        self.watermark_cursor = 0
        self.watermark_timeout = getattr(args, 'watermark_timeout_seconds', 2.0)
        # Direct callers injecting only a mock consumer retain the synchronous
        # test seam. The executable always supplies a separate Kafka consumer.
        self.watermarks = (WatermarkReader(watermark_consumer, args.topic, self.watermark_timeout)
                           if watermark_consumer is not None else None)

    def assigned(self, consumer, partitions):
        previous = consumer.committed(partitions, timeout=5) if partitions else ()
        offsets = {part.partition: part for part in previous}
        self.partitions.clear()
        self.order.clear()
        for part in partitions:
            committed = offsets[part.partition]
            if committed.error:
                raise KafkaException(committed.error)
            watermarks = consumer.get_watermark_offsets(part, timeout=5)
            if watermarks is None:
                raise RuntimeError('Cannot establish the retained Kafka range')
            low, high = watermarks
            start = committed.offset if committed.offset >= 0 else low
            if start < low or start > high:
                raise RuntimeError('Committed position is outside retention; operator recovery is required')
            part.offset = start
            self.partitions[part.partition] = Partition(part.partition, start, high=high, lag_available=1)
            self.order.append(part.partition)
        consumer.assign(partitions)
        # Reconcile retained client pauses on every assignment, including drain.
        self.control_fetch(self.stop.is_set() or self.drain_token() is not None)
        if self.watermarks is not None:
            self.watermarks.set_partitions(self.partitions.values())
        self.metrics.increment('rebalances_total')
        LOGGER.info('assigned partitions=%s', [part.partition for part in partitions])

    def revoked(self, consumer, partitions):
        self.collect()
        self.commit(partitions)
        self.forget(partitions)

    def lost(self, consumer, partitions):
        # Ownership is already lost. Do not commit offsets, including completed work.
        self.forget(partitions)

    def forget(self, partitions):
        for part in partitions:
            state = self.partitions.pop(part.partition, None)
            if state is not None and state.pending:
                token = self.drain_token()
                if token is not None:
                    # Later assignment cannot confirm the prior owner's unfinished offsets.
                    self.interrupted_drain = token
                    (self.drain_dir / 'ack').unlink(missing_ok=True)
        self.order = deque(number for number in self.order if number in self.partitions)
        if self.watermarks is not None:
            self.watermarks.set_partitions(self.partitions.values())
        # Futures/delivery callbacks keep the OLD Partition object. Their results
        # can never finish records in a later assignment of the same partition.

    def owns(self, state):
        return self.partitions.get(state.number) is state

    def retry(self, request, reason, *, failed_publish=False):
        if failed_publish:
            self.metrics.increment('failed_publish_errors_total')
        else:
            self.metrics.increment('retries_total')
        delay = min(self.args.retry_max_seconds,
                    self.args.retry_initial_seconds * 2 ** min(max(request.attempts - 1, 0), 16))
        request.retry_at = monotonic() + delay * random.uniform(0.8, 1.0)
        if request.attempts == 1 or request.attempts & (request.attempts - 1) == 0:
            LOGGER.warning('retry partition=%s offset=%s reason=%s attempt=%s',
                           request.message.partition(), request.message.offset(), reason, request.attempts)

    def collect(self):
        for future, (state, request) in list(self.futures.items()):
            if not future.done():
                continue
            del self.futures[future]
            request.future = None
            # Retrieve even orphaned failures so shutdown does not hide exceptions.
            result = future.result()
            if not self.owns(state):
                continue
            if result.outcome == 'stored':
                request.complete = True
                self.metrics.increment('stored_total')
                if result.invalid_input:
                    self.metrics.increment('invalid_input_total')
                if result.conflict:
                    self.metrics.increment('input_conflicts_total')
                    LOGGER.error('input_conflict partition=%s offset=%s', state.number, request.message.offset())
            elif result.outcome == 'failed':
                request.failure = result
            else:
                if result.http_status in (401, 403, 404, 405, 422):
                    self.metrics.increment('configuration_errors_total')
                    LOGGER.error('API configuration error status=%s; request retained', result.http_status)
                self.retry(request, result.reason)

    def send_failed(self, state, request):
        failure = request.failure
        request.attempts += 1
        message = request.message
        headers = [('source_topic', message.topic().encode()),
                   ('source_partition', str(message.partition()).encode()),
                   ('source_offset', str(message.offset()).encode()),
                   ('source_message_key', message.key()),
                   ('source_value_is_null', b'true' if message.value() is None else b'false'),
                   ('failure_reason', failure.reason.encode()),
                   ('failure_http_status', str(failure.http_status).encode()),
                   ('request_id', request.request_id.encode()),
                   ('failed_at', datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z').encode())]

        def delivered(error, _message):
            if not self.owns(state):
                return
            request.delivery_pending = False
            if error is not None:
                self.retry(request, 'failed_topic_delivery', failed_publish=True)
                return
            request.complete = True
            self.metrics.increment('failed_total')
            LOGGER.error('failed_request partition=%s offset=%s reason=%s delivery=confirmed',
                         state.number, message.offset(), failure.reason)

        try:
            self.producer.produce(self.args.failed_topic,
                                  key=f'{message.topic()}:{state.number}:{message.offset()}'.encode(),
                                  value=message.value() if message.value() is not None else b'',
                                  headers=headers, on_delivery=delivered)
            request.delivery_pending = True
        except (BufferError, KafkaException):
            self.retry(request, 'failed_topic_unavailable', failed_publish=True)

    def dispatch(self):
        now = monotonic()
        # Failed-topic sends do not need HTTP slots. Bound them by the same buffer.
        for state in self.partitions.values():
            for request in state.pending.values():
                if (request.failure is not None and not request.complete
                        and not request.delivery_pending and request.retry_at <= now):
                    self.send_failed(state, request)
        # Keep the cursor AFTER the last submission, including when the final
        # HTTP slot is used; otherwise the first hot partition can starve others.
        while len(self.futures) < self.args.concurrency:
            submitted = False
            for _ in range(len(self.order)):
                number = self.order[0]
                self.order.rotate(-1)
                state = self.partitions[number]
                for request in state.pending.values():
                    if (request.complete or request.future is not None
                            or request.failure is not None or request.retry_at > now):
                        continue
                    request.attempts += 1
                    future = self.executor.submit(self.api.predict, request.message.value(), request.request_id)
                    request.future = future
                    self.futures[future] = (state, request)
                    submitted = True
                    break
                if submitted:
                    break
            if not submitted:
                break

    def commit(self, partitions=None):
        selected = set(self.partitions) if partitions is None else {part.partition for part in partitions}
        targets = []
        for number, state in self.partitions.items():
            if number in selected:
                position = state.completed_offset()
                if position > state.committed:
                    targets.append(TopicPartition(self.args.topic, number, position))
        if not targets:
            return
        try:
            results = self.consumer.commit(offsets=targets, asynchronous=False)
        except KafkaException:
            self.metrics.increment('commit_errors_total')
            LOGGER.warning('position commit unavailable; completed requests retained')
            return
        requested = {part.partition: part.offset for part in targets}
        for part in results or []:
            state = self.partitions.get(part.partition)
            if part.error or state is None or requested.get(part.partition) != part.offset:
                self.metrics.increment('commit_errors_total')
                continue
            state.committed = part.offset
            while state.pending and next(iter(state.pending)) < part.offset:
                state.pending.popitem(last=False)

    def control_fetch(self, stopping):
        total = sum(len(state.pending) for state in self.partitions.values())
        for state in self.partitions.values():
            paused = (stopping or total >= self.args.max_buffered
                      or len(state.pending) >= self.args.max_partition_buffered)
            if paused != state.paused:
                part = TopicPartition(self.args.topic, state.number)
                if paused:
                    self.consumer.pause([part])
                else:
                    if state.rewind is not None:
                        self.consumer.seek(TopicPartition(self.args.topic, state.number, state.rewind))
                        state.rewind = None
                    self.consumer.resume([part])
                state.paused = paused

    def drain_token(self):
        if self.drain_dir is None:
            return None
        try:
            return (self.drain_dir / 'request').read_text(encoding='ascii')
        except FileNotFoundError:
            (self.drain_dir / 'ack').unlink(missing_ok=True)
            return None

    def receive(self, message, *, draining=False):
        if message.error():
            if message.error().code() == KafkaError._PARTITION_EOF:
                return
            # A corrupted/expired record must not be skipped by a later commit.
            # Restart from the last confirmed position after fixing broker errors.
            raise KafkaException(message.error())
        state = self.partitions.get(message.partition())
        if state is None:
            raise RuntimeError('Received a request without partition ownership')
        offset = message.offset()
        if offset < state.committed or offset in state.pending:
            raise RuntimeError('Kafka delivered an unexpected repeated position')
        if state.pending and offset <= next(reversed(state.pending)):
            raise RuntimeError('Kafka request positions are not increasing')
        if draining:
            # Poll still services rebalances and may return a prefetched message.
            # Never stage it or advance its offset. Rewind before fetching on cancel.
            if state.rewind is None:
                state.rewind = offset
            return
        request_id = str(uuid5(NAMESPACE_URL, f'{message.topic()}:{message.partition()}:{offset}'))
        state.pending[offset] = Pending(message, request_id)
        state.high = max(state.high, offset + 1)
        self.metrics.increment('received_total')

    def update_metrics(self):
        now = monotonic()
        states = list(self.partitions.values())
        if self.watermarks is not None:
            results = self.watermarks.snapshot()
            # Allow a full worst-case sweep plus scheduling margin. Even if the
            # reader stalls, old successful samples eventually become unavailable.
            max_age = max(5.0, len(states) * (self.watermark_timeout +
                                           max(0.2, 1.0 / max(1, len(states)))) + 1.0)
            for state in states:
                result = results.get(state.number)
                if result is not None and result[0] is state:
                    _, values, sampled_at = result
                    self.apply_watermark(state, values)
                    state.watermark_at = sampled_at
                if now - state.watermark_at > max_age:
                    state.lag_available = 0
        elif states and now >= self.next_watermark:
            # Compatibility for callers supplying only a consumer test double.
            state = states[self.watermark_cursor % len(states)]
            self.watermark_cursor += 1
            self.next_watermark = now + max(0.2, 1.0 / len(states))
            try:
                values = self.consumer.get_watermark_offsets(
                    TopicPartition(self.args.topic, state.number), timeout=self.watermark_timeout)
                self.apply_watermark(state, values)
            except KafkaException:
                state.lag_available = 0
        if now - self.last_metrics < 0.5:
            return
        self.last_metrics = now
        self.metrics.snapshot({
            'lag': {state.number: max(0, state.high - state.committed) for state in states},
            'lag_available': {state.number: state.lag_available for state in states},
            'committed_offset': {state.number: state.committed for state in states},
            'buffered': {state.number: len(state.pending) for state in states},
            'oldest_pending_seconds': {state.number: max((now - r.received_at for r in state.pending.values()
                                                         if not r.complete), default=0) for state in states},
            'in_flight': {None: len(self.futures)},
        })

    def apply_watermark(self, state, values):
        if values is None:
            state.lag_available = 0
            return
        low, high = values
        floor = max(state.committed, (next(reversed(state.pending)) + 1) if state.pending else 0)
        state.high = max(high, floor)
        state.lag_available = 1
        if state.committed < low:
            raise RuntimeError('Unfinished requests expired from Kafka retention')

    def run(self):
        stopping_at = None
        try:
            if self.drain_dir is not None:
                self.drain_dir.mkdir(mode=0o700, exist_ok=True)
                (self.drain_dir / 'ready').touch()
            self.consumer.subscribe([self.args.topic], on_assign=self.assigned,
                                    on_revoke=self.revoked, on_lost=self.lost)
            while True:
                now = monotonic()
                if self.stop.is_set() and stopping_at is None:
                    stopping_at = now
                self.producer.poll(0)
                self.collect()
                if now - self.last_commit >= self.args.commit_interval_seconds:
                    self.commit()
                    self.last_commit = now
                token = self.drain_token()
                frozen = token is not None or stopping_at is not None
                self.control_fetch(frozen)
                self.dispatch()
                self.update_metrics()
                settled = not self.futures and not any(state.pending for state in self.partitions.values())
                if token is not None and settled and token != self.interrupted_drain:
                    ack = self.drain_dir / 'ack'
                    try:
                        acknowledged = ack.read_text(encoding='ascii')
                    except FileNotFoundError:
                        acknowledged = None
                    if acknowledged != token:
                        temp = self.drain_dir / 'ack.tmp'
                        temp.write_text(token, encoding='ascii')
                        temp.replace(ack)
                if stopping_at is not None and (settled or now - stopping_at >= self.args.shutdown_seconds):
                    break
                if any(future.done() for future in self.futures):
                    poll_timeout = 0.0
                elif self.futures or any(not request.complete and request.failure is None
                                         for state in self.partitions.values()
                                         for request in state.pending.values()):
                    poll_timeout = 0.005
                else:
                    poll_timeout = 0.05
                message = self.consumer.poll(poll_timeout)
                if message is not None:
                    # A request received during this poll is included only if the gate is still open.
                    frozen = frozen or self.stop.is_set() or self.drain_token() is not None
                    self.control_fetch(frozen)
                    self.receive(message, draining=frozen)
                    if not frozen:
                        for _ in range(63):
                            total = sum(len(state.pending) for state in self.partitions.values())
                            if (total >= self.args.max_buffered
                                    or all(state.paused for state in self.partitions.values())):
                                break
                            next_msg = self.consumer.poll(0.0)
                            if next_msg is None:
                                break
                            frozen = self.stop.is_set() or self.drain_token() is not None
                            self.control_fetch(frozen)
                            self.receive(next_msg, draining=frozen)
                            if frozen:
                                break
        finally:
            try:
                self.collect()
                self.commit()
            finally:
                try:
                    self.consumer.close()
                finally:
                    if self.watermarks is not None:
                        self.watermarks.close()
                    self.partitions.clear()
                    self.executor.shutdown(wait=True, cancel_futures=True)
                    close_api = getattr(self.api, 'close', None)
                    if callable(close_api):
                        close_api()
                    # Unacknowledged failed records remain uncommitted.
                    self.producer.poll(0)


def _env_str(name, default):
    raw = os.getenv(name)
    return default if raw is None or raw == '' else raw


def _env_int(parser, name, default):
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        parser.error(f'Invalid integer for {name}')


def _env_float(parser, name, default):
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        parser.error(f'Invalid number for {name}')


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bootstrap-servers', default=os.getenv('KAFKA_BOOTSTRAP_SERVERS'))
    parser.add_argument('--api-url', default=_env_str('CONVERSION_API_URL',
                       'http://recommendation-api:8000/internal/conversion-predictions'))
    parser.add_argument('--token-file', default='/run/secrets/recommendation_token')
    parser.add_argument('--topic', default=_env_str('CONVERSION_WORKER_TOPIC', 'rec_conversion_request'))
    parser.add_argument('--failed-topic',
                        default=_env_str('CONVERSION_WORKER_FAILED_TOPIC', 'rec_conversion_request_failed'))
    parser.add_argument('--group-id', default=_env_str('CONVERSION_WORKER_GROUP_ID', 'rec_conversion_request'))
    parser.add_argument('--concurrency', type=int, default=_env_int(parser, 'CONVERSION_WORKER_CONCURRENCY', 8))
    parser.add_argument('--max-buffered', type=int, default=_env_int(parser, 'CONVERSION_WORKER_MAX_BUFFERED', 256))
    parser.add_argument('--max-partition-buffered', type=int,
                        default=_env_int(parser, 'CONVERSION_WORKER_MAX_PARTITION_BUFFERED', 64))
    parser.add_argument('--api-timeout-seconds', type=float,
                        default=_env_float(parser, 'CONVERSION_WORKER_API_TIMEOUT_SECONDS', 6.0))
    parser.add_argument('--retry-initial-seconds', type=float, default=0.5)
    parser.add_argument('--retry-max-seconds', type=float, default=30)
    parser.add_argument('--commit-interval-seconds', type=float,
                        default=_env_float(parser, 'CONVERSION_WORKER_COMMIT_INTERVAL_SECONDS', 0.5))
    parser.add_argument('--shutdown-seconds', type=float, default=10)
    parser.add_argument('--watermark-timeout-seconds', type=float,
                        default=_env_float(parser, 'CONVERSION_WORKER_WATERMARK_TIMEOUT_SECONDS', 2.0))
    parser.add_argument('--metrics-host', default='127.0.0.1')
    parser.add_argument('--metrics-port', type=int, default=9108)
    args = parser.parse_args(argv)
    if not args.bootstrap_servers or not args.group_id.strip():
        parser.error('Kafka bootstrap servers and a stable consumer group are required')
    if args.topic == args.failed_topic or not all(re.fullmatch(r'[a-z0-9_]+', name)
                                                  for name in (args.topic, args.failed_topic)):
        parser.error('Input and failed topics must be different lowercase snake_case names')
    if not 1 <= args.concurrency <= args.max_buffered or args.max_partition_buffered < 1:
        parser.error('Require 1 <= concurrency <= max-buffered and positive partition capacity')
    intervals = (args.api_timeout_seconds, args.retry_initial_seconds, args.retry_max_seconds,
                 args.commit_interval_seconds, args.shutdown_seconds, args.watermark_timeout_seconds)
    if any(not math.isfinite(value) or value <= 0 for value in intervals):
        parser.error('Timeout, retry, commit and shutdown intervals must be finite and positive')
    if args.retry_max_seconds < args.retry_initial_seconds or not 0 <= args.metrics_port <= 65535:
        parser.error('Invalid retry bounds or metrics port')
    return args


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    token = Path(args.token_file).read_text(encoding='ascii').strip()
    api = ConversionApiClient(args.api_url, token, args.api_timeout_seconds)
    consumer = Consumer({'bootstrap.servers': args.bootstrap_servers, 'group.id': args.group_id,
                         'enable.auto.commit': False, 'enable.auto.offset.store': False,
                         'auto.offset.reset': 'error', 'allow.auto.create.topics': False,
                         'partition.assignment.strategy': 'range', 'group.protocol': 'classic',
                         'socket.timeout.ms': 5000, 'fetch.wait.max.ms': 100,
                         'queued.max.messages.kbytes': 16384})
    producer = Producer({'bootstrap.servers': args.bootstrap_servers, 'acks': 'all',
                         'enable.idempotence': True, 'allow.auto.create.topics': False,
                         'message.timeout.ms': 10000, 'queue.buffering.max.messages': args.max_buffered,
                         'message.max.bytes': 2097152})
    # Never subscribe, assign or poll this connection: no FetchRequest can hold
    # up its ListOffsets requests. Only the reader thread queries/closes it.
    watermark_consumer = Consumer({
        'bootstrap.servers': args.bootstrap_servers, 'group.id': args.group_id,
        'enable.auto.commit': False, 'allow.auto.create.topics': False,
        'socket.timeout.ms': max(5000, math.ceil(args.watermark_timeout_seconds * 1000)),
    })
    worker = ConversionRequestWorker(consumer, producer, api, args,
                                     watermark_consumer=watermark_consumer, drain_dir=DRAIN_DIR)
    server = worker.metrics.serve(args.metrics_host, args.metrics_port)
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: worker.stop.set())
    LOGGER.info('conversion request worker started concurrency=%s metrics_port=%s',
                args.concurrency, server.server_address[1])
    try:
        worker.run()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
