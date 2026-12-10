"""Verify conversion request worker lag calculation, prefix commit, failed delivery, and alert rules."""

import argparse
from concurrent.futures import wait
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from confluent_kafka import KafkaException, TopicPartition

from conversion_request_worker import ApiResult, ConversionRequestWorker, Metrics, Partition, parse_args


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
        self.last_watermark_timeout = None
        self.assigned_partitions = []
        self.commits = []
        self.commit_calls = []

    def committed(self, partitions, timeout=5):
        return [FakeCommitted(part.partition, self.committed_offsets.get(part.partition, -1))
                for part in partitions]

    def get_watermark_offsets(self, part, timeout=5):
        self.last_watermark_timeout = timeout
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
        watermark_timeout_seconds=0.5,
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


class ConversionRequestWorkerTests(unittest.TestCase):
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

    def test_watermark_availability_expires_and_recovers(self):
        with patch('conversion_request_worker.monotonic', return_value=100.0) as clock:
            worker, consumer, _, _ = self._new_worker(committed=10, watermarks=(0, 15))
            available = 'rec_conversion_request_lag_available{partition="0"}'
            lag = 'rec_conversion_request_lag{partition="0"}'

            consumer.watermark_error = KafkaException('broker timeout')
            clock.return_value = 104.0
            worker.update_metrics()
            snap = _metric_snapshot(worker.metrics)
            self.assertEqual(consumer.last_watermark_timeout, 0.5)
            self.assertEqual((snap[available], snap[lag]), (1.0, 5.0))

            consumer.watermark_error = None
            consumer.watermarks[0] = None
            clock.return_value = 105.0
            worker.update_metrics()
            snap = _metric_snapshot(worker.metrics)
            self.assertEqual((snap[available], snap[lag]), (0.0, 5.0))

            consumer.watermarks[0] = (0, 18)
            clock.return_value = 106.0
            worker.update_metrics()
            snap = _metric_snapshot(worker.metrics)
            self.assertEqual((snap[available], snap[lag]), (1.0, 8.0))

    def test_watermark_recovery_checks_kafka_retention(self):
        with patch('conversion_request_worker.monotonic', return_value=100.0) as clock:
            worker, consumer, _, _ = self._new_worker(committed=10, watermarks=(0, 15))
            consumer.watermark_error = KafkaException('broker timeout')
            clock.return_value = 101.0
            worker.update_metrics()

            consumer.watermark_error = None
            consumer.watermarks[0] = (11, 15)
            clock.return_value = 102.0
            with self.assertRaisesRegex(RuntimeError, 'expired from Kafka retention'):
                worker.update_metrics()
            self.assertEqual(worker.partitions[0].last_watermark_success, 100.0)

    def test_partition_without_watermark_sample_is_unavailable(self):
        worker, _, _, _ = self._new_worker()
        worker.partitions[1] = Partition(1, committed=10)
        worker.update_metrics()
        self.assertEqual(_metric_snapshot(worker.metrics)['rec_conversion_request_lag_available{partition="1"}'], 0.0)

    def test_watermark_timeout_accepts_environment_and_cli_override(self):
        with patch.dict('os.environ', {}, clear=True):
            args = ['--bootstrap-servers', 'broker:9092']
            self.assertEqual(parse_args(args).watermark_timeout_seconds, 0.5)
            with patch.dict('os.environ', {'CONVERSION_WORKER_WATERMARK_TIMEOUT_SECONDS': '0.75'}):
                self.assertEqual(parse_args(args).watermark_timeout_seconds, 0.75)
                self.assertEqual(parse_args(args + ['--watermark-timeout-seconds', '0.25']).watermark_timeout_seconds,
                                 0.25)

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
        pending = worker.partitions[0].pending[10]
        with patch('conversion_request_worker.monotonic', return_value=pending.received_at + 1.0):
            worker.update_metrics()
        snap = _metric_snapshot(worker.metrics)
        self.assertEqual(snap['rec_conversion_request_committed_offset{partition="0"}'], 10.0)
        self.assertEqual(snap['rec_conversion_request_committed_offset{partition="1"}'], 21.0)
        self.assertEqual(snap['rec_conversion_request_lag{partition="0"}'], 2.0)
        self.assertEqual(snap['rec_conversion_request_lag{partition="1"}'], 0.0)
        self.assertGreater(snap['rec_conversion_request_oldest_pending_seconds{partition="0"}'], 0.0)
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
