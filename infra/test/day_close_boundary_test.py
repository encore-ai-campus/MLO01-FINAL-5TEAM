"""Exercise the day-close adapter against two consecutive replay boundaries."""

from copy import deepcopy
import importlib.util
import json
from pathlib import Path, PurePosixPath
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / 'srcs/kubernetes/day-close'
sys.path.insert(0, str(SOURCE))
SPEC = importlib.util.spec_from_file_location('boundary_runner', SOURCE / 'boundary_runner.py')
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
TEST_RUN = 'day-close-check-15x'
TOPIC = 'day-close-check-15x-actions'


class DriverTargetTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(namespace='default', state_application='delta-loader-operator',
                                    state_pod=None, state_container=None)
        self.app = dict(metadata={}, spec={'suspend': False}, status={
            'applicationState': {'state': 'RUNNING'}, 'submissionID': 'current',
            'driverInfo': {'podName': 'delta-driver-1'}})
        self.pod = dict(metadata={'labels': {
            'spark-role': 'driver', 'sparkoperator.k8s.io/app-name': self.args.state_application,
            'sparkoperator.k8s.io/submission-id': 'current'}},
            status={'phase': 'Running', 'containerStatuses': [
                {'name': 'sidecar', 'ready': True},
                {'name': 'spark-kubernetes-driver', 'ready': True}]})

    def test_resolve_after_restart(self):
        for name in ('delta-driver-1', 'delta-driver-2'):
            self.app['status']['driverInfo']['podName'] = name
            with patch.object(runner, 'kube', side_effect=[json.dumps(self.app), json.dumps(self.pod)]):
                self.assertEqual(runner.state_target(self.args), ('pod/' + name, 'spark-kubernetes-driver'))

    def test_suspended(self):
        self.app['spec']['suspend'] = True
        with patch.object(runner, 'kube', return_value=json.dumps(self.app)) as get:
            self.assertIsNone(runner.state_target(self.args))
            get.assert_called_once()

    def test_missing_stale_or_unready(self):
        stale = deepcopy(self.pod)
        stale['metadata']['labels']['sparkoperator.k8s.io/submission-id'] = 'old'
        self.pod['status']['containerStatuses'][1]['ready'] = False
        for raw in ('', json.dumps(stale), json.dumps(self.pod)):
            with patch.object(runner, 'kube', side_effect=[json.dumps(self.app), raw]):
                self.assertIsNone(runner.state_target(self.args))

    def test_legacy(self):
        self.args.state_application = None
        self.assertEqual(runner.state_target(self.args), ('deployment/delta-loader', 'driver'))


def fixture(day, offset):
    cut = f'2019-11-0{day}T00:00:00Z'
    record = dict(schema_version=1, replay_run_id=TEST_RUN, behavior_topic=TOPIC,
                  boundary_time_utc=cut, behavior_end_offsets={'0': offset}, record_kind='day_boundary',
                  boundary_id=str(day) * 64, offset_semantics='next_offset_exclusive')
    receipt = dict(run_id=TEST_RUN, action_topic=TOPIC, boundary_time_utc=cut,
                   end_offsets={'0': offset}, boundary_id=record['boundary_id'],
                   completed_offsets={stage: {'0': offset} for stage in ('decision', 'redis', 'delta')},
                   delta_version=day, delta_uri=f's3a://test/silver/{TEST_RUN}/silver_behavior')
    metrics = [dict(partition=0, rows=offset, distinct_offsets=offset, minimum=0, maximum=offset - 1)]
    completion = dict(replay_run_id=TEST_RUN, complete_before_utc=cut, all_stages_drained=True,
                      coverage_checked=True, delta_versions={'silver_behavior': day},
                      source_end_offsets={'0': [0, offset]}, raw_coverage=metrics, clean_coverage=metrics)
    return cut, record, receipt, completion


class BoundaryRunnerTest(unittest.TestCase):
    def setUp(self):
        self.first = fixture(2, 2)
        self.second = fixture(3, 5)
        self.records = {entry[0]: json.dumps(entry[1]) for entry in (self.second, self.first)}
        self.args = SimpleNamespace(namespace='default', redis_pod='redis-test', redis_container='redis',
                                    state_pod='delta-test', state_container='driver', run_id=TEST_RUN,
                                    action_topic=TOPIC, receipt_root=PurePosixPath('/state/day-close-input'),
                                    october_parquet='/state/test/October.parquet', submit=True,
                                    silver_root='s3a://test/silver', template=SOURCE / 'job.yaml',
                                    attempt=1, retry_day=None, publish_fallback=False, image=None)
        self.jobs = {}

    def kube(self, namespace, *args, stdin=None):
        if args[0] == 'get':
            job = self.jobs.get(args[2])
            return json.dumps(job) if job else ''
        self.assertEqual(args[:3], ('create', '-f', '-'))
        job = json.loads(stdin)
        self.jobs[job['metadata']['name']] = job
        return 'created'

    def evidence(self, args, target, container, script, *paths):
        if script == runner.READ_BOUNDARIES:
            return self.records
        result = self.first if '/2019-11-01/' in paths[0] else self.second
        return result[2:]

    def poll(self):
        with patch.object(runner, 'pod_json', self.evidence), patch.object(runner, 'kube', self.kube):
            runner.reconcile(self.args)

    def test_two_boundaries_in_order_with_duplicate_polls(self):
        self.poll()
        self.poll()
        self.assertEqual(len(self.jobs), 1)
        [first] = self.jobs.values()
        first['status'] = {'conditions': [{'type': 'Complete', 'status': 'True'}]}
        self.poll()
        self.poll()
        self.assertEqual(len(self.jobs), 2)
        for day, version, job in zip(('2019-11-01', '2019-11-02'), ('2', '3'), self.jobs.values()):
            a = job['metadata']['annotations']
            self.assertEqual(a[runner.ANNOTATION + 'utc-day'], day)
            self.assertEqual(a[runner.ANNOTATION + 'delta-version'], version)
            self.assertEqual(job['spec']['template']['spec']['containers'][0]['name'], 'verify-staged')

    def test_pending_redis_until_it_catches_up(self):
        self.first[2]['completed_offsets']['redis']['0'] = 1
        self.poll()
        self.assertEqual(self.jobs, {})
        self.first[2]['completed_offsets']['redis']['0'] = 2
        self.poll()
        self.assertEqual(len(self.jobs), 1)

    def test_rejects_wrong_boundary_id_and_incomplete_delta(self):
        _, record, receipt, completion = self.first
        wrong = dict(receipt, boundary_id='f' * 64)
        with self.assertRaisesRegex(ValueError, 'different replay boundary'):
            runner.validate_receipts(record, wrong, completion)
        incomplete = deepcopy(completion)
        incomplete['raw_coverage'][0]['distinct_offsets'] = 1
        with self.assertRaisesRegex(ValueError, 'incomplete or duplicated'):
            runner.validate_receipts(record, receipt, incomplete)

    def test_final_record_is_not_a_calendar_boundary(self):
        cut, record, _, _ = self.second
        self.records[cut] = json.dumps(dict(record, record_kind='final', input_end_reason='end_limit'))
        self.assertEqual(len(list(runner.boundaries(self.records, TEST_RUN, TOPIC))), 1)

    def test_retry_pins_delta_and_targets_one_day(self):
        self.poll()
        [job] = self.jobs.values()
        job['status'] = {'conditions': [{'type': 'Failed', 'status': 'True'}]}
        with self.assertRaisesRegex(RuntimeError, 'retry this snapshot'):
            self.poll()
        self.args.attempt = 2
        self.args.retry_day = '2019-11-01'
        self.poll()
        retry = list(self.jobs.values())[1]
        attrs = [job['metadata']['annotations'], retry['metadata']['annotations']]
        self.assertEqual([a[runner.ANNOTATION + 'completion-sha256'] for a in attrs],
                         [attrs[0][runner.ANNOTATION + 'completion-sha256']] * 2)
        self.assertEqual(retry['metadata']['annotations'][runner.ANNOTATION + 'attempt'], '2')

    def test_kafka_transaction_markers_are_not_delta_rows(self):
        _, record, receipt, completion = self.second
        completion['coverage_mode'] = runner.MODE
        completion['source_offset_ranges'] = {'0': [[0, 2], [3, 5]]}
        for key in ('raw_coverage', 'clean_coverage'):
            completion[key] = [dict(partition=0, rows=4, distinct_offsets=4,
                                    offset_ranges=[[0, 2], [3, 5]])]
        self.assertTrue(runner.validate_receipts(record, receipt, completion))
        completion['clean_coverage'][0]['offset_ranges'] = [[0, 2], [4, 5]]
        with self.assertRaisesRegex(ValueError, 'offsets differ'):
            runner.validate_receipts(record, receipt, completion)

    def test_automatic_job_builds_its_own_proof_before_publication(self):
        self.args.automatic = True
        self.args.kafka = 'kafka:9092'
        self.args.refined_topic = 'test-refined'
        self.args.redis_group = 'test-redis-group'
        self.args.bronze_root = 's3a://test/bronze'
        self.args.start_offsets = {'0': 0}
        self.args.wait_seconds = 60
        self.args.image = 'test-image'
        self.args.online = True
        self.args.spark_publisher = True
        self.args.online_redis_secret = 'test-redis'
        self.args.interest_definition_version = '1'
        with patch.object(runner, 'pod_json', return_value=self.records) as probe:
            with patch.object(runner, 'kube', self.kube):
                runner.reconcile(self.args)
        probe.assert_called_once()
        [job] = self.jobs.values()
        pod = job['spec']['template']['spec']
        self.assertEqual([item['name'] for item in pod['initContainers']],
                         ['wait-for-processing', 'quality', 'rank', 'interest'])
        self.assertEqual(pod['containers'][0]['args'][-1], 'publish')
        self.assertNotIn('envFrom', pod['containers'][0])
        self.assertIn({'name': 'BOUNDARY_SPARK_PUBLISHER', 'value': '1'}, pod['containers'][0]['env'])
        self.assertIn(self.first[1]['boundary_id'], pod['initContainers'][0]['args'][-1])
        self.assertEqual({c['image'] for c in pod['initContainers'] + pod['containers']}, {'test-image'})


if __name__ == '__main__':
    unittest.main()
