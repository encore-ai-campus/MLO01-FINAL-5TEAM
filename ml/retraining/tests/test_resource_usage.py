"""Task observation must preserve ML results and make missing measurements explicit."""
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ml.retraining import resource_usage as usage


class ResourceUsageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'ML_RETRAINING_OUTPUT_ROOT': str(self.root)}))
        self.context = {'run_id': 'memory-test', 'model': 'rec_model', 'replay_run_id': 'replay-test',
                        'snapshot_id': 'snapshot-test', 'code_version': 'a' * 40}
        self.counter = {'process_peak_rss_bytes': 1024, 'cgroup_peak_bytes': 2048,
                        'cgroup_current_bytes': 1536, 'cgroup_limit_bytes': 8192,
                        'oom_kill_count': 0, 'errors': []}
        self.reader = self.enterContext(patch.object(usage, 'snapshot', return_value=self.counter))
        self.enterContext(patch.object(usage, 'task_metadata', return_value={
            'airflow_run_id': 'memory-test', 'dag_id': 'common_model_retraining',
            'task_id': 'rec_model.train', 'attempt': 1, 'hostname': 'test-pod',
            'image_git_commit': 'a' * 40}))

    def records(self):
        return [json.loads(p.read_bytes()) for p in self.root.rglob('*.json')]

    def test_result_arguments_and_context_are_preserved(self):
        before = deepcopy(self.context)
        result = object()
        fn = Mock(return_value=result)
        self.assertIs(usage.record_stage('train')(fn)(self.context, 42, flag=True), result)
        fn.assert_called_once_with(self.context, 42, flag=True)
        self.assertEqual(self.context, before)
        record, = self.records()
        self.assertEqual(record['outcome'], 'success')
        self.assertEqual(record['run_id'], 'memory-test')
        self.assertEqual(record['after']['cgroup_peak_bytes'], 2048)
        self.assertGreaterEqual(record['elapsed_seconds'], 0)

    def test_original_failure_is_preserved_and_recorded(self):
        error = ValueError('original ML failure')
        fn = Mock(side_effect=error)
        with self.assertRaises(ValueError) as caught:
            usage.record_stage('train')(fn)(self.context)
        self.assertIs(caught.exception, error)
        record, = self.records()
        self.assertEqual(record['outcome'], 'failed')
        self.assertEqual(record['exception_type'], 'ValueError')

    def test_observation_failure_never_turns_success_into_failure(self):
        self.reader.side_effect = OSError('unavailable')
        self.assertEqual(usage.record_stage('prepare')(lambda _: 'prepared')(self.context), 'prepared')
        record, = self.records()
        self.assertIsNone(record['after'])
        self.assertEqual(len(record['observation_errors']), 2)

    def test_write_failure_does_not_mask_success_or_original_failure(self):
        with patch.object(usage, 'write_record', side_effect=OSError('disk full')):
            self.assertEqual(usage.record_stage('train')(lambda _: 7)(self.context), 7)
            error = RuntimeError('ML failed')
            with self.assertRaises(RuntimeError) as caught:
                usage.record_stage('apply')(Mock(side_effect=error))(self.context)
            self.assertIs(caught.exception, error)

    def test_retries_preserve_separate_evidence(self):
        decorated = usage.record_stage('compare')(lambda _: 'keep')
        decorated(self.context)
        decorated(self.context)
        self.assertEqual(len(self.records()), 2)

    def test_missing_output_root_does_not_collect_or_write(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(usage.record_stage('train')(lambda _: 1)(self.context), 1)
        self.reader.assert_not_called()
        self.assertFalse(self.records())

    def test_invalid_run_cannot_escape_output_root(self):
        for value in ('../other', '/root', 'bad/name'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                usage.write_record(self.root, {**self.context, 'run_id': value}, 'train', {})
        self.assertFalse(self.records())

    def test_unknown_model_or_stage_is_rejected(self):
        with self.assertRaises(ValueError):
            usage.record_stage('arbitrary')
        with self.assertRaises(ValueError):
            usage.write_record(self.root, {**self.context, 'model': 'other'}, 'train', {})

    def test_cgroup_mount_root_is_respected(self):
        mount = '36 35 0:32 /kubepods/pod1 /sys/fs/cgroup rw - cgroup2 cgroup rw'
        self.assertEqual(usage.cgroup_directory('0::/kubepods/pod1/container1', mount),
                         Path('/sys/fs/cgroup/container1'))
        self.assertIsNone(usage.cgroup_directory('0::/outside', mount))
        self.assertIsNone(usage.cgroup_directory('5:memory:/old', mount))

    def test_cgroup_private_namespace_and_escaped_mount_are_supported(self):
        mount = r'36 35 0:32 / /sys/fs/cgroup\040space rw - cgroup2 cgroup rw'
        self.assertEqual(usage.cgroup_directory('0::/', mount), Path('/sys/fs/cgroup space'))
        with self.assertRaises(ValueError):
            usage.cgroup_directory('0::/../../host', mount)

    def test_kernel_limit_max_and_invalid_values_are_not_zero_measurements(self):
        path = self.root / 'counter'
        for value, expected in [('max', None), ('0', 0), ('123', 123)]:
            path.write_text(value)
            self.assertEqual(usage.read_number(path), expected)
        for value in ('-1', 'NaN', '3.5', ''):
            path.write_text(value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                usage.read_number(path)

class LinuxSnapshotTests(unittest.TestCase):
    def test_linux_rss_is_kib_and_native_peak_is_not_sampled_working_set(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, value in [('memory.peak','4096'),('memory.current','2048'),('memory.max','max'),
                                ('memory.events','oom 1\noom_kill 0\n')]:
                (root / name).write_text(value)
            original = Path.read_text
            def text(path, *args, **kwargs):
                if str(path).replace('\\','/') == '/proc/self/cgroup':
                    return '0::/test'
                if str(path).replace('\\','/') == '/proc/self/mountinfo':
                    return '36 35 0:32 / /sys/fs/cgroup rw - cgroup2 cgroup rw'
                return original(path, *args, **kwargs)
            with patch.object(usage.sys, 'platform', 'linux'), patch.object(usage, 'resource',
                    SimpleNamespace(RUSAGE_SELF=0, getrusage=lambda _: SimpleNamespace(ru_maxrss=12))), \
                    patch.object(Path, 'read_text', text), patch.object(usage, 'cgroup_directory', return_value=root):
                result = usage.snapshot()
            self.assertEqual(result['process_peak_rss_bytes'], 12 * 1024)
            self.assertEqual(result['cgroup_peak_bytes'], 4096)
            self.assertEqual(result['cgroup_current_bytes'], 2048)
            self.assertIsNone(result['cgroup_limit_bytes'])
            self.assertEqual(result['oom_kill_count'], 0)
            self.assertFalse(result['errors'])

    def test_non_linux_and_missing_native_peak_are_explicit(self):
        with patch.object(usage.sys, 'platform', 'win32'):
            self.assertIsNone(usage.snapshot()['process_peak_rss_bytes'])
            self.assertIn('not_linux', usage.snapshot()['errors'])
        with patch.object(usage.sys, 'platform', 'linux'), patch.object(usage, 'resource', None), \
                patch.object(Path, 'read_text', side_effect=OSError('not mounted')):
            result = usage.snapshot()
            self.assertIsNone(result['cgroup_peak_bytes'])
            self.assertIn('cgroup_scope_unresolved', result['errors'])

    def test_decorated_airflow_paths_keep_results_and_emit_both_models(self):
        from ml.retraining.airflow_tasks import add_model_tasks
        from ml.retraining.tests.test_publishing_contract import PublishingContractTests
        from ml.retraining.tests.test_steps import quality
        harness = PublishingContractTests('test_keep_and_defer_release_without_registering_or_switching')
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {'ML_RETRAINING_OUTPUT_ROOT': tmp}), \
                patch.object(usage, 'snapshot', return_value={'process_peak_rss_bytes': 1}), \
                patch.object(usage, 'task_metadata', return_value={}):
            for model, count in [('rec_model',6),('conversion_model',5)]:
                context, policy, worker = harness.inputs(model, 'keep')
                self.assertEqual(add_model_tasks(model, context, quality(), policy, worker), 'keep')
                records = list((Path(tmp)/context['run_id']/model/'resources').glob('*.json'))
                self.assertEqual(len(records), count)
                self.assertEqual({json.loads(p.read_bytes())['stage'] for p in records},
                    {'prepare','train','compare','register','apply'} | ({'relations'} if model=='rec_model' else set()))
                worker.switch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
