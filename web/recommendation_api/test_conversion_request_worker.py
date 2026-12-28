"""Verify conversion request worker lag calculation, prefix commit, failed delivery, and alert rules."""

import argparse
from concurrent.futures import Future, wait
from pathlib import Path
import re
import signal
from threading import Event, Thread
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

from confluent_kafka import KafkaException, TopicPartition

from conversion_request_worker import ApiResult, ConversionRequestWorker, Metrics, main, parse_args


class FakeMessage:
    def __init__(self, topic, partition, offset, value=b'{}', key=b'k', error=None):
        self._topic = topic
        self._partition = partition
        self._offset = offset
        self._value = value
        self._key = key
        self._error = error

    def topic(self):
        return self._topic

    def partition(self):
        return self._partition

    def offset(self):
        return self._offset

    def value(self):
        return self._value

    def key(self):
        return self._key

    def error(self):
        return self._error


class FakeCommitted:
    def __init__(self, partition, offset, error=None):
        self.partition = partition
        self.offset = offset
        self.error = error


class FakeConsumer:
    def __init__(self, committed_offsets, watermarks):
        self.committed_offsets = dict(committed_offsets)
        self.watermarks = dict(watermarks)
        self.watermark_error = None
        self.assigned_partitions = []
        self.commits = []
        self.commit_calls = []

    def committed(self, partitions, timeout=5):
        return [FakeCommitted(part.partition, self.committed_offsets.get(part.partition, -1))
                for part in partitions]

    def get_watermark_offsets(self, part, timeout=5):
        if self.watermark_error is not None:
            raise self.watermark_error
        return self.watermarks.get(part.partition)

    def assign(self, partitions):
        self.assigned_partitions = list(partitions)

    def commit(self, offsets=None, asynchronous=False):
        self.commit_calls.append([(part.partition, part.offset) for part in offsets])
        results = []
        for part in offsets:
            self.committed_offsets[part.partition] = part.offset
            results.append(FakeCommitted(part.partition, part.offset))
        self.commits.extend(results)
        return results

    def pause(self, partitions):
        pass

    def resume(self, partitions):
        pass


class FakeProducer:
    def __init__(self):
        self.produced = []
        self.raise_on_produce = None

    def produce(self, topic, key=None, value=None, headers=None, on_delivery=None):
        if self.raise_on_produce is not None:
            raise self.raise_on_produce
        self.produced.append({
            'topic': topic,
            'key': key,
            'value': value,
            'headers': headers,
            'on_delivery': on_delivery,
        })

    def poll(self, timeout):
        return 0


class ScriptedApi:
    def __init__(self, outcomes):
        self.outcomes = dict(outcomes)
        self.calls = []

    def predict(self, value, request_id):
        key = value.decode('utf-8')
        self.calls.append(key)
        spec = self.outcomes[key]
        if callable(spec):
            return spec()
        if isinstance(spec, list):
            return spec.pop(0)
        return spec


def _make_args():
    return argparse.Namespace(
        topic='rec_conversion_request',
        failed_topic='rec_conversion_request_failed',
        concurrency=4,
        max_buffered=64,
        max_partition_buffered=32,
        retry_initial_seconds=0.01,
        retry_max_seconds=0.05,
        commit_interval_seconds=0.5,
        shutdown_seconds=5.0,
    )


def _metric_snapshot(metrics):
    out = {}
    for line in metrics.render().decode('utf-8').splitlines():
        if not line or line.startswith('#'):
            continue
        name, val = line.rsplit(' ', 1)
        out[name] = float(val)
    return out


def _parse_alert_rules(path):
    raw_text = path.read_text(encoding='utf-8')
    try:
        import yaml
        return yaml.safe_load(raw_text)
    except ModuleNotFoundError:
        pass
    # Minimal fallback parser when PyYAML is not installed in the serving container.
    rules = []
    current = None
    in_expr_block = False
    expr_lines = []
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if in_expr_block:
            if line.startswith('          '):
                expr_lines.append(stripped)
                continue
            current['expr'] = ' '.join(expr_lines)
            expr_lines = []
            in_expr_block = False
        if stripped.startswith('- alert:'):
            current = {'alert': stripped.split(':', 1)[1].strip()}
            rules.append(current)
        elif current is not None and line.startswith('        expr:'):
            rhs = line.split(':', 1)[1].strip()
            if rhs in ('>-', '|', '>'):
                in_expr_block = True
                expr_lines = []
            else:
                current['expr'] = rhs
    if in_expr_block and current is not None:
        current['expr'] = ' '.join(expr_lines)
    return {'groups': [{'name': 'rec_conversion_request', 'rules': rules}]}


class StickyPauseConsumer(FakeConsumer):
    """Application pause survives assign(), even after a temporary loss of ownership."""

    def __init__(self, sizes):
        super().__init__({i: 2 for i in range(len(sizes))},
                         {i: (0, 2 + n) for i, n in enumerate(sizes)})
        self.paused = set()
        self.positions = {}
        self.transitions = []

    def committed(self, partitions, timeout=5):
        if not partitions:
            raise AssertionError('empty assignment must not query offsets')
        return super().committed(partitions, timeout)

    def assign(self, partitions):
        super().assign(partitions)
        self.positions = {p.partition: p.offset for p in partitions}

    def change(self, operation, partitions):
        numbers = {p.partition for p in partitions}
        if not numbers or not numbers <= self.positions.keys():
            raise AssertionError('fetch transition outside assignment')
        self.transitions.append((operation, numbers))
        if operation == 'pause':
            self.paused.update(numbers)
        else:
            self.paused.difference_update(numbers)

    def pause(self, partitions):
        self.change('pause', partitions)

    def resume(self, partitions):
        self.change('resume', partitions)

    def poll(self, timeout):
        for p in self.assigned_partitions:
            n = p.partition
            offset = self.positions[n]
            if n not in self.paused and offset < self.watermarks[n][1]:
                self.positions[n] += 1
                return FakeMessage(p.topic, n, offset)
        return None


class AssignmentTests(unittest.TestCase):
    def worker(self, sizes):
        args = _make_args()
        args.max_buffered, args.max_partition_buffered = 256, 64
        consumer = StickyPauseConsumer(sizes)
        worker = ConversionRequestWorker(consumer, FakeProducer(), ScriptedApi({}), args)
        self.addCleanup(worker.executor.shutdown, wait=True)
        parts = [TopicPartition(args.topic, i) for i in range(len(sizes))]
        worker.assigned(consumer, parts)
        return worker, consumer, parts

    def read(self, worker, complete=False):
        seen = []
        worker.control_fetch(False)
        while (message := worker.consumer.poll(0)) is not None:
            worker.receive(message)
            n, offset = message.partition(), message.offset()
            seen.append((n, offset))
            if complete:
                worker.partitions[n].pending[offset].complete = True
                worker.commit()
            worker.control_fetch(False)
        return seen

    def cycle(self, sizes, callback):
        worker, consumer, parts = self.worker(sizes)
        self.assertEqual(len(self.read(worker)), sum(sizes))
        self.assertEqual(consumer.paused, {i for i, n in enumerate(sizes)
                                           if n == 64 or sum(sizes) == 256})
        getattr(worker, callback)(consumer, parts)
        consumer.assign([])
        self.assertFalse(consumer.commit_calls)
        for i, n in enumerate(sizes):
            consumer.watermarks[i] = (0, 2 + n + 2)
        worker.assigned(consumer, parts)
        seen = self.read(worker, complete=True)
        expected = [(i, offset) for i, n in enumerate(sizes) for offset in range(2, 4 + n)]
        self.assertEqual(len(seen), len(expected))
        self.assertCountEqual(seen, expected)
        self.assertEqual(consumer.committed_offsets, {i: 4 + n for i, n in enumerate(sizes)})

    def test_reassignment_during_drain_stays_paused(self):
        worker, consumer, parts = self.worker([3])
        with patch.object(worker, 'drain_token', return_value='pending'):
            worker.assigned(consumer, parts)
            self.assertEqual(consumer.paused, {0})
            self.assertIsNone(consumer.poll(0))
        worker.control_fetch(False)
        self.assertEqual(consumer.paused, set())

    def test_normal_reassignment(self):
        self.cycle([2] * 4, 'lost')

    def test_full_queue_after_loss_or_revoke(self):
        for callback in ('lost', 'revoked'):
            with self.subTest(callback=callback):
                self.cycle([64] * 4, callback)

    def test_global_pause_across_six_partitions(self):
        self.cycle([43, 43, 43, 43, 42, 42], 'lost')

    def test_single_hot_partition(self):
        self.cycle([64, 2, 2, 2], 'lost')

    def test_normal_backpressure_only_changes_on_transitions(self):
        worker, consumer, _ = self.worker([65])
        self.assertEqual(len(self.read(worker)), 64)
        worker.control_fetch(False)
        self.assertIsNone(consumer.poll(0))
        worker.partitions[0].pending[2].complete = True
        worker.commit()
        self.assertEqual(self.read(worker, complete=True), [(0, 66)])
        self.assertEqual([op for op, _ in consumer.transitions], ['resume', 'pause', 'resume', 'pause'])
        self.assertEqual(consumer.committed_offsets[0], 3)

    def test_empty_then_changed_ownership_and_shutdown(self):
        worker, consumer, parts = self.worker([64, 64, 2])
        self.read(worker)
        worker.lost(consumer, parts)
        consumer.transitions.clear()
        worker.assigned(consumer, [])
        self.assertFalse(worker.partitions or worker.order or consumer.positions or consumer.transitions)
        worker.assigned(consumer, parts[1:])
        self.assertEqual(consumer.paused, {0})
        self.assertEqual(len(self.read(worker, complete=True)), 66)
        self.assertEqual(consumer.committed_offsets[0], 2)
        worker.revoked(consumer, parts[1:])
        worker.stop.set()
        consumer.transitions.clear()
        worker.assigned(consumer, parts)
        self.assertEqual(consumer.paused, {0, 1, 2})
        self.assertTrue(all(op == 'pause' for op, _ in consumer.transitions))

    def test_lost_completion_cannot_commit_new_owner_or_skip_unfinished_prefix(self):
        worker, consumer, parts = self.worker([3])
        self.read(worker)
        old = worker.partitions[0]
        late = Future()
        worker.futures[late] = old, old.pending[2]
        old.pending[3].complete = True
        worker.lost(consumer, parts)
        worker.assigned(consumer, parts)
        self.read(worker)
        new = worker.partitions[0]
        self.assertIsNot(old, new)
        self.assertEqual([p.request_id for p in old.pending.values()],
                         [p.request_id for p in new.pending.values()])
        late.set_result(ApiResult('stored'))
        worker.collect()
        worker.commit()
        self.assertFalse(new.pending[2].complete or consumer.commit_calls)
        new.pending[2].complete = new.pending[4].complete = True
        worker.revoked(consumer, parts)
        self.assertEqual(consumer.commit_calls, [[(0, 3)]])
        worker.assigned(consumer, parts)
        self.assertEqual(self.read(worker, complete=True), [(0, 3), (0, 4)])
        self.assertEqual(consumer.committed_offsets[0], 5)

    def test_failed_topic_callback_from_lost_assignment_cannot_ack_replay(self):
        worker, consumer, parts = self.worker([1])
        self.read(worker)
        old = worker.partitions[0]
        old.pending[2].failure = ApiResult('failed', 'invalid', 400)
        worker.send_failed(old, old.pending[2])
        worker.lost(consumer, parts)
        worker.assigned(consumer, parts)
        self.read(worker)
        worker.producer.produced[0]['on_delivery'](None, None)
        worker.commit()
        self.assertFalse(worker.partitions[0].pending[2].complete)
        self.assertFalse(consumer.commit_calls)

    def test_commit_failure_replays_same_id_then_advances_once(self):
        worker, consumer, parts = self.worker([1])
        worker.api.outcomes['{}'] = ApiResult('stored')
        with patch.object(worker.api, 'predict', wraps=worker.api.predict) as predict:
            for attempt in range(2):
                self.assertEqual(self.read(worker), [(0, 2)])
                worker.dispatch()
                self.assertFalse(wait(list(worker.futures), timeout=2).not_done)
                worker.collect()
                if attempt == 0:
                    with patch.object(consumer, 'commit', side_effect=KafkaException('timeout')):
                        worker.revoked(consumer, parts)
                    self.assertEqual(consumer.committed_offsets[0], 2)
                    worker.assigned(consumer, parts)
                else:
                    worker.commit()
            self.assertEqual(predict.call_count, 2)
            self.assertEqual(predict.call_args_list[0], predict.call_args_list[1])
        self.assertEqual(consumer.commit_calls, [[(0, 3)]])

    def test_out_of_retention_does_not_resume_or_skip(self):
        worker, consumer, parts = self.worker([1])
        worker.lost(consumer, parts)
        consumer.transitions.clear()
        consumer.watermarks[0] = (3, 4)
        with self.assertRaisesRegex(RuntimeError, 'outside retention'):
            worker.assigned(consumer, parts)
        worker.commit()
        self.assertFalse(consumer.transitions or consumer.commit_calls)


class ConversionRequestWorkerTests(unittest.TestCase):
    def _background_worker(self, reader=None):
        consumer = FakeConsumer({0: 10}, {0: (0, 10)})
        if reader is None:
            reader = FakeConsumer({}, {0: (0, 15)})
        reader.close = lambda: None
        worker = ConversionRequestWorker(consumer, FakeProducer(), ScriptedApi({}),
                                         _make_args(), watermark_consumer=reader)
        self.addCleanup(worker.executor.shutdown, wait=True)
        self.addCleanup(worker.watermarks.close)
        worker.assigned(consumer, [TopicPartition('rec_conversion_request', 0)])
        return worker, reader

    def _wait_sample(self, worker, predicate):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            sample = worker.watermarks.snapshot().get(0)
            if sample is not None and predicate(sample):
                return sample
            sleep(0.01)
        self.fail('Background watermark sample did not arrive')

    def test_background_slow_lookup_does_not_block_metrics_and_recovers_after_failure(self):
        reader = FakeConsumer({}, {0: (0, 15)})
        entered, release = Event(), Event()
        observed_timeouts = []

        def delayed(part, timeout):
            observed_timeouts.append(timeout)
            entered.set()
            release.wait(2)
            sleep(0.15)  # A successful broker query taking longer than the old 0.1s limit.
            if reader.watermark_error:
                raise reader.watermark_error
            return reader.watermarks[part.partition]

        reader.get_watermark_offsets = delayed
        # Install the slow lookup before assignment starts the reader thread.
        worker, _ = self._background_worker(reader)
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(2))
        started = monotonic()
        worker.update_metrics()
        self.assertLess(monotonic() - started, 0.1)
        self.assertEqual(worker.partitions[0].lag_available, 1)
        self.assertEqual(worker.partitions[0].high, 10)
        release.set()
        # The sample timestamp is the lookup start, which precedes entered.set().
        self._wait_sample(worker, lambda sample: sample[1] == (0, 15))
        worker.update_metrics()
        self.assertEqual(worker.partitions[0].high, 15)
        self.assertEqual(worker.partitions[0].lag_available, 1)
        self.assertTrue(all(value == 2.0 for value in observed_timeouts))

        reader.watermark_error = KafkaException('broker unavailable')
        worker.watermarks.wake.set()
        self._wait_sample(worker, lambda sample: sample[1] is None)
        worker.update_metrics()
        self.assertEqual(worker.partitions[0].lag_available, 0)
        reader.watermark_error = None
        worker.watermarks.wake.set()
        self._wait_sample(worker, lambda sample: sample[1] == (0, 15))
        worker.update_metrics()
        self.assertEqual(worker.partitions[0].lag_available, 1)

    def test_background_none_and_stale_samples_are_unavailable(self):
        worker, reader = self._background_worker()
        reader.watermarks[0] = None
        self._wait_sample(worker, lambda sample: sample[1] is None)
        worker.update_metrics()
        self.assertEqual(worker.partitions[0].lag_available, 0)
        reader.watermarks[0] = (0, 15)
        self._wait_sample(worker, lambda sample: sample[1] == (0, 15))
        worker.watermarks.close()
        worker.update_metrics()
        self.assertEqual(worker.partitions[0].lag_available, 1)
        with patch('conversion_request_worker.monotonic', return_value=monotonic() + 60):
            worker.update_metrics()
        self.assertEqual(worker.partitions[0].lag_available, 0)

    def test_background_retention_expiry_still_stops_worker(self):
        worker, reader = self._background_worker()
        reader.watermarks[0] = (11, 15)
        self._wait_sample(worker, lambda sample: sample[1] == (11, 15))
        with self.assertRaisesRegex(RuntimeError, 'expired from Kafka retention'):
            worker.update_metrics()

    def test_background_late_result_is_discarded_after_reassignment(self):
        worker, reader = self._background_worker()
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def delayed(part, timeout):
            entered.set()
            release.wait(2)
            return (11, 99)

        reader.get_watermark_offsets = delayed
        self.assertTrue(entered.wait(2))
        old_state = worker.partitions[0]
        worker.forget([TopicPartition('rec_conversion_request', 0)])
        worker.assigned(worker.consumer, [TopicPartition('rec_conversion_request', 0)])
        release.set()
        worker.watermarks.close()
        self.assertIsNot(worker.partitions[0], old_state)
        self.assertNotIn(0, worker.watermarks.snapshot())
        worker.update_metrics()
        self.assertEqual(worker.partitions[0].high, 10)

    def test_background_consumer_is_closed_on_its_reader_thread(self):
        worker, reader = self._background_worker()
        from threading import current_thread
        closed_on = []
        reader.close = lambda: closed_on.append(current_thread().name)
        worker.watermarks.close()
        self.assertEqual(closed_on, ['conversion-watermarks'])
        self.assertFalse(worker.watermarks.thread.is_alive())

    def test_main_keeps_watermark_queries_off_the_subscription_consumer(self):
        # Exercise the entry point with a local, one-poll shutdown. The two
        # consumers must stay separate even when no partition has arrived yet.
        primary, reader = Mock(), Mock()
        signals = {}

        def stop_after_poll(timeout):
            self.assertEqual(primary.poll.call_count, 1)
            signals[signal.SIGTERM](signal.SIGTERM, None)
            return None

        primary.poll.side_effect = stop_after_poll
        with (
            patch.dict('os.environ', {'KAFKA_BOOTSTRAP_SERVERS': 'test:9092'}, clear=True),
            patch.object(Path, 'read_text', return_value='worker-test'),
            patch('conversion_request_worker.logging.basicConfig'),
            patch('conversion_request_worker.Consumer', side_effect=[primary, reader]),
            patch('conversion_request_worker.DRAIN_DIR', Path(self.enterContext(tempfile.TemporaryDirectory()))),
            patch('conversion_request_worker.Producer'),
            patch.object(Metrics, 'serve'),
            patch('conversion_request_worker.signal.signal', side_effect=signals.__setitem__),
        ):
            main([])

        primary.subscribe.assert_called_once()
        primary.poll.assert_called_once()
        primary.close.assert_called_once()
        reader.subscribe.assert_not_called()
        reader.poll.assert_not_called()
        reader.close.assert_called_once()

    def test_drain_waits_for_commit_and_rewinds_unaccepted_prefetch(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        token = '1' * 32
        first_started, complete_http, allow_commit, seek_seen = Event(), Event(), Event(), Event()
        errors = []
        args = _make_args()
        args.commit_interval_seconds = 0.02
        blocked = Event()

        def predict():
            first_started.set()
            if not complete_http.wait(4):
                raise RuntimeError('Fixture waited too long')
            return ApiResult('stored')

        api = ScriptedApi({'first': predict, 'prefetch': ApiResult('stored')})
        consumer = FakeConsumer({0: 10}, {0: (0, 12)})
        confirmed = consumer.commit
        consumer.commit = lambda offsets, asynchronous: (
            confirmed(offsets, asynchronous) if allow_commit.is_set() else [])
        consumer.seek = Mock(side_effect=lambda _: seek_seen.set())
        consumer.pause = Mock(side_effect=lambda _: blocked.set())
        first = FakeMessage(args.topic, 0, 10, b'first')
        prefetched = FakeMessage(args.topic, 0, 11, b'prefetch')
        poll_messages = [first]
        consumer.subscribe = lambda topics, on_assign, **_: on_assign(consumer, [TopicPartition(args.topic, 0)])
        consumer.close = Mock()

        def poll(timeout):
            sleep(min(timeout, 0.01))
            return poll_messages.pop(0) if poll_messages else None

        consumer.poll = poll
        worker = ConversionRequestWorker(consumer, FakeProducer(), api, args, drain_dir=root)

        def run():
            try:
                worker.run()
            except Exception as exc:
                errors.append(exc)

        thread = Thread(target=run, daemon=True)
        thread.start()
        try:
            self.assertTrue(first_started.wait(3))
            (root / 'request').write_text(token, encoding='ascii')
            self.assertTrue(blocked.wait(3))
            poll_messages.append(prefetched)
            deadline = monotonic() + 3
            while worker.partitions[0].rewind is None and monotonic() < deadline:
                sleep(0.01)
            self.assertEqual(worker.partitions[0].rewind, 11)
            self.assertFalse((root / 'ack').exists())
            complete_http.set()
            deadline = monotonic() + 3
            while not worker.partitions[0].pending[10].complete and monotonic() < deadline:
                sleep(0.01)
            self.assertTrue(worker.partitions[0].pending[10].complete)
            self.assertFalse((root / 'ack').exists())
            allow_commit.set()
            deadline = monotonic() + 3
            while not (root / 'ack').exists() and monotonic() < deadline:
                sleep(0.01)
            self.assertEqual((root / 'ack').read_text(encoding='ascii'), token)
            self.assertEqual(consumer.committed_offsets, {0: 11})
            self.assertEqual(api.calls, ['first'])
            (root / 'request').unlink()
            self.assertTrue(seek_seen.wait(3))
            self.assertEqual(consumer.seek.call_args.args[0].offset, 11)
            poll_messages.append(prefetched)
            deadline = monotonic() + 3
            while consumer.committed_offsets[0] != 12 and monotonic() < deadline:
                sleep(0.01)
            self.assertEqual(consumer.committed_offsets, {0: 12})
            self.assertEqual(api.calls, ['first', 'prefetch'])
        finally:
            complete_http.set()
            allow_commit.set()
            worker.stop.set()
            thread.join(8)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors)

    def test_six_partitions_keep_valid_samples_for_a_full_watermark_sweep(self):
        consumer = FakeConsumer({i: 10 for i in range(6)}, {i: (0, 15) for i in range(6)})
        worker = ConversionRequestWorker(consumer, FakeProducer(), ScriptedApi({}),
                                         _make_args(), watermark_consumer=Mock())
        self.addCleanup(worker.executor.shutdown, wait=True)
        self.addCleanup(worker.watermarks.close)
        # Supply timestamps deterministically instead of sleeping for a full sweep.
        with patch.object(worker.watermarks, 'set_partitions'):
            worker.assigned(consumer, [TopicPartition(worker.args.topic, i) for i in range(6)])
        samples = {i: (state, (0, 15), 100.0) for i, state in worker.partitions.items()}
        samples[1] = (worker.partitions[1], None, 105.0)
        samples[2] = (worker.partitions[2], (0, 18), 105.0)
        with (
            patch.object(worker.watermarks, 'snapshot', return_value=samples),
            patch('conversion_request_worker.monotonic', side_effect=[106.0, 115.0]),
        ):
            worker.update_metrics()
            self.assertEqual(worker.partitions[0].lag_available, 1)
            self.assertEqual(worker.partitions[1].lag_available, 0)
            worker.update_metrics()
            self.assertEqual(worker.partitions[0].lag_available, 0)
            self.assertEqual(worker.partitions[2].lag_available, 1)
            self.assertEqual(worker.partitions[2].high, 18)

    def test_watermark_timeout_configuration(self):
        with patch.dict('os.environ', {'CONVERSION_WORKER_WATERMARK_TIMEOUT_SECONDS': '3.5'}):
            self.assertEqual(parse_args(['--bootstrap-servers', 'test:9092']).watermark_timeout_seconds, 3.5)
            self.assertEqual(parse_args(['--bootstrap-servers', 'test:9092',
                                        '--watermark-timeout-seconds', '2']).watermark_timeout_seconds, 2)
        for value in ('0', '-1', 'nan', 'inf'):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                parse_args(['--bootstrap-servers', 'test:9092', '--watermark-timeout-seconds', value])

    def _new_worker(self, committed=10, watermarks=(0, 10), outcomes=None):
        consumer = FakeConsumer({0: committed}, {0: watermarks})
        producer = FakeProducer()
        api = ScriptedApi(outcomes or {})
        worker = ConversionRequestWorker(consumer, producer, api, _make_args())
        self.addCleanup(worker.executor.shutdown, wait=True)
        worker.assigned(consumer, [TopicPartition('rec_conversion_request', 0)])
        return worker, consumer, producer, api

    def test_lag_updates_on_receive_and_never_undercounts_pending(self):
        worker, consumer, _, _ = self._new_worker(committed=10, watermarks=(0, 10))
        worker.receive(FakeMessage('rec_conversion_request', 0, 10))
        worker.receive(FakeMessage('rec_conversion_request', 0, 11))

        # Force metrics snapshot BEFORE watermark polling runs.
        worker.next_watermark = 10**12
        worker.last_metrics = 0.0
        worker.update_metrics()
        snap = _metric_snapshot(worker.metrics)
        self.assertGreaterEqual(snap['rec_conversion_request_lag{partition="0"}'], 2.0)

        # Broker reports a higher high-watermark -> lag rises accordingly.
        consumer.watermarks[0] = (0, 15)
        worker.next_watermark = 0.0
        worker.last_metrics = 0.0
        worker.update_metrics()
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_lag{partition="0"}'], 5.0)

        # Broker briefly returns a stale lower high-watermark -> floor protects pending tail + 1.
        consumer.watermarks[0] = (0, 10)
        worker.next_watermark = 0.0
        worker.last_metrics = 0.0
        worker.update_metrics()
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_lag{partition="0"}'], 2.0)

        # Broker watermark lookup error marks lag_available = 0 cleanly.
        consumer.watermark_error = KafkaException('broker timeout')
        worker.next_watermark = 0.0
        worker.last_metrics = 0.0
        worker.update_metrics()
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_lag_available{partition="0"}'], 0.0)

    def test_prefix_commit_holds_until_earlier_retry_succeeds(self):
        outcomes = {
            'req-10': [ApiResult('retry', 'dependency_timeout'), ApiResult('stored')],
            'req-11': ApiResult('stored'),
        }
        worker, consumer, _, _ = self._new_worker(committed=10, watermarks=(0, 12), outcomes=outcomes)
        worker.receive(FakeMessage('rec_conversion_request', 0, 10, value=b'req-10'))
        worker.receive(FakeMessage('rec_conversion_request', 0, 11, value=b'req-11'))

        worker.dispatch()
        wait(list(worker.futures))
        worker.collect()
        worker.commit()

        state = worker.partitions[0]
        self.assertFalse(state.pending[10].complete)
        self.assertTrue(state.pending[11].complete)
        self.assertEqual(state.completed_offset(), 10)
        self.assertEqual(state.committed, 10)
        self.assertEqual(consumer.commit_calls, [])

        # Clear retry backoff and complete offset 10 -> prefix jumps to 12.
        state.pending[10].retry_at = 0.0
        worker.dispatch()
        wait(list(worker.futures))
        worker.collect()
        worker.commit()

        self.assertEqual(state.completed_offset(), 12)
        self.assertEqual(state.committed, 12)
        self.assertEqual(consumer.commit_calls[-1], [(0, 12)])
        worker.last_metrics = 0.0
        worker.update_metrics()
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_committed_offset{partition="0"}'], 12.0)

    def test_failed_request_commits_only_after_failed_topic_delivery_callback(self):
        outcomes = {'bad-10': ApiResult('failed', 'invalid_envelope', 422)}
        worker, consumer, producer, _ = self._new_worker(committed=10, watermarks=(0, 11), outcomes=outcomes)
        worker.receive(FakeMessage('rec_conversion_request', 0, 10, value=b'bad-10'))

        worker.dispatch()
        wait(list(worker.futures))
        worker.collect()

        # Dispatch sends to failed topic; commit must wait for delivery callback.
        worker.dispatch()
        state = worker.partitions[0]
        self.assertEqual(len(producer.produced), 1)
        self.assertEqual(producer.produced[0]['topic'], 'rec_conversion_request_failed')
        self.assertTrue(state.pending[10].delivery_pending)
        self.assertFalse(state.pending[10].complete)
        worker.commit()
        self.assertEqual(state.committed, 10)
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_failed_total'], 0.0)

        # Delivery failure increments failed_publish_errors_total and retries.
        producer.produced[0]['on_delivery']('broker-error', None)
        self.assertFalse(state.pending[10].delivery_pending)
        self.assertFalse(state.pending[10].complete)
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_failed_publish_errors_total'], 1.0)
        self.assertEqual(snap['rec_conversion_request_failed_total'], 0.0)

        # Retry produce succeeds and delivery callback confirms -> complete=True and commit advances to 11.
        state.pending[10].retry_at = 0.0
        worker.dispatch()
        self.assertEqual(len(producer.produced), 2)
        producer.produced[1]['on_delivery'](None, None)
        self.assertTrue(state.pending[10].complete)
        worker.commit()
        self.assertEqual(state.committed, 11)
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_failed_total'], 1.0)

    def test_multipartition_stalled_partition_does_not_block_other_partition_commit(self):
        outcomes = {
            'p0-10': ApiResult('retry', 'dependency_timeout'),
            'p0-11': ApiResult('stored'),
            'p1-20': ApiResult('stored'),
        }
        consumer = FakeConsumer({0: 10, 1: 20}, {0: (0, 12), 1: (0, 21)})
        producer = FakeProducer()
        api = ScriptedApi(outcomes)
        worker = ConversionRequestWorker(consumer, producer, api, _make_args())
        self.addCleanup(worker.executor.shutdown, wait=True)
        worker.assigned(
            consumer,
            [TopicPartition('rec_conversion_request', 0), TopicPartition('rec_conversion_request', 1)],
        )

        worker.receive(FakeMessage('rec_conversion_request', 0, 10, value=b'p0-10'))
        worker.receive(FakeMessage('rec_conversion_request', 0, 11, value=b'p0-11'))
        worker.receive(FakeMessage('rec_conversion_request', 1, 20, value=b'p1-20'))

        worker.dispatch()
        wait(list(worker.futures))
        worker.collect()
        worker.commit()

        self.assertEqual(worker.partitions[0].committed, 10)
        self.assertEqual(worker.partitions[1].committed, 21)
        self.assertEqual(consumer.commit_calls, [[(1, 21)]])

        worker.next_watermark = 10**12
        worker.last_metrics = 0.0
        # A fast run can finish within the same monotonic clock tick as receive().
        received_at = worker.partitions[0].pending[10].received_at
        with patch('conversion_request_worker.monotonic', return_value=received_at + 1.0):
            worker.update_metrics()
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_committed_offset{partition="0"}'], 10.0)
        self.assertEqual(snap['rec_conversion_request_committed_offset{partition="1"}'], 21.0)
        self.assertEqual(snap['rec_conversion_request_lag{partition="0"}'], 2.0)
        self.assertEqual(snap['rec_conversion_request_lag{partition="1"}'], 0.0)
        self.assertEqual(snap['rec_conversion_request_oldest_pending_seconds{partition="0"}'], 1.0)
        self.assertEqual(snap['rec_conversion_request_oldest_pending_seconds{partition="1"}'], 0.0)

    def test_failed_topic_synchronous_buffer_error_retries_until_delivered(self):
        outcomes = {'bad-10': ApiResult('failed', 'invalid_envelope', 422)}
        worker, _, producer, _ = self._new_worker(committed=10, watermarks=(0, 11), outcomes=outcomes)
        worker.receive(FakeMessage('rec_conversion_request', 0, 10, value=b'bad-10'))

        worker.dispatch()
        wait(list(worker.futures))
        worker.collect()

        producer.raise_on_produce = BufferError('local producer queue full')
        worker.dispatch()

        state = worker.partitions[0]
        self.assertEqual(len(producer.produced), 0)
        self.assertFalse(state.pending[10].delivery_pending)
        self.assertFalse(state.pending[10].complete)
        worker.commit()
        self.assertEqual(state.committed, 10)
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_failed_publish_errors_total'], 1.0)
        self.assertEqual(snap['rec_conversion_request_failed_total'], 0.0)

        producer.raise_on_produce = None
        state.pending[10].retry_at = 0.0
        worker.dispatch()
        self.assertEqual(len(producer.produced), 1)
        self.assertTrue(state.pending[10].delivery_pending)
        producer.produced[0]['on_delivery'](None, None)
        self.assertTrue(state.pending[10].complete)
        worker.commit()
        self.assertEqual(state.committed, 11)
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_failed_publish_errors_total'], 1.0)
        self.assertEqual(snap['rec_conversion_request_failed_total'], 1.0)

    def test_alert_rules_exist_and_match_exported_metric_names(self):
        alerts_path = Path(__file__).resolve().parent.parent / 'monitoring' / 'conversion-request-alerts.yml'
        parsed = _parse_alert_rules(alerts_path)
        rules = [rule for group in parsed['groups'] for rule in group['rules']]
        by_name = {rule['alert']: rule for rule in rules}
        expected_alerts = {
            'rec_conversion_request_failed',
            'rec_conversion_input_conflict',
            'rec_conversion_request_lag_high',
            'rec_conversion_request_lag_unavailable',
            'rec_conversion_request_partition_stalled',
        }
        self.assertEqual(set(by_name), expected_alerts)

        metrics = Metrics()
        metrics.increment('failed_total')
        metrics.increment('input_conflicts_total')
        metrics.snapshot({
            'lag': {0: 1},
            'lag_available': {0: 1},
            'committed_offset': {0: 10},
            'buffered': {0: 1},
            'oldest_pending_seconds': {0: 5.0},
            'in_flight': {None: 0},
        })
        exported_names = set()
        for line in metrics.render().decode('utf-8').splitlines():
            if line.startswith('# TYPE '):
                exported_names.add(line.split()[2])

        for name, rule in by_name.items():
            referenced = set(re.findall(r'rec_conversion_request_[a-z0-9_]+', rule['expr']))
            self.assertTrue(referenced, f'No metrics referenced in {name}')
            self.assertTrue(
                referenced.issubset(exported_names),
                f'Alert {name} references unknown metrics: {sorted(referenced - exported_names)}',
            )


if __name__ == '__main__':
    unittest.main()
