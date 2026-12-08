"""Metrics startup keeps mount points and active workers; known reasons stay distinct."""
import os
from pathlib import Path
import tempfile
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from prometheus_client.parser import text_string_to_metric_families
from serving_metrics import ServingMetrics, initialize_multiprocess_storage


class MetricsInitializationTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'posix', 'Linux container directory lease')
    def test_initialization_retains_mount_and_unrelated_files_but_clears_reused_pid(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            inode = directory.stat().st_ino
            reused_pid = directory / 'counter_1.db'
            unrelated = directory / 'application.db'
            reused_pid.write_text('old container PID 1 counter')
            unrelated.write_text('keep')
            with patch.dict(os.environ, {'PROMETHEUS_MULTIPROC_DIR': temporary}):
                with initialize_multiprocess_storage():
                    self.assertFalse(reused_pid.exists())
                    reused_pid.write_text('current API counter')
                    with self.assertRaisesRegex(RuntimeError, 'already owned'):
                        initialize_multiprocess_storage()
                    self.assertEqual(reused_pid.read_text(), 'current API counter')
                with initialize_multiprocess_storage():
                    self.assertFalse(reused_pid.exists())
            self.assertEqual(directory.stat().st_ino, inode)
            self.assertEqual(unrelated.read_text(), 'keep')

    @unittest.skipUnless(os.name == 'posix', 'Linux exec preserves an inheritable flock descriptor')
    def test_exec_retains_lock_until_process_exit_and_preserves_live_metrics(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            ready = directory / 'ready'
            child = ("from pathlib import Path; import sys,time; "
                     "from prometheus_client import Counter; "
                     "Counter('lease_test', 'lease test').inc(7); "
                     "Path(sys.argv[1]).write_text('ready'); time.sleep(30)")
            environment = {**os.environ, 'PROMETHEUS_MULTIPROC_DIR': temporary}
            process = subprocess.Popen([sys.executable, '-m', 'serving_metrics', sys.executable, '-c', child, str(ready)],
                                       env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 5
                while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(ready.exists(), 'Server child did not reach exec')
                files = {file: file.read_bytes() for file in directory.glob('*.db')}
                self.assertTrue(files)
                with patch.dict(os.environ, {'PROMETHEUS_MULTIPROC_DIR': temporary}):
                    with self.assertRaisesRegex(RuntimeError, 'already owned'):
                        initialize_multiprocess_storage()
                self.assertEqual({file: file.read_bytes() for file in files}, files)
            finally:
                if process.poll() is None:
                    process.terminate()
                process.communicate(timeout=5)
            with patch.dict(os.environ, {'PROMETHEUS_MULTIPROC_DIR': temporary}):
                with initialize_multiprocess_storage():
                    self.assertEqual(list(directory.glob('*.db')), [])
            self.assertTrue(ready.exists())

    def test_unset_or_blank_uses_single_process_and_non_directory_fails(self):
        for value in (None, '', '   '):
            with self.subTest(value=value), patch.dict(os.environ, {}, clear=True):
                if value is not None:
                    os.environ['PROMETHEUS_MULTIPROC_DIR'] = value
                self.assertIsNone(initialize_multiprocess_storage())
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / 'not-a-directory'
            file.write_text('keep')
            with patch.dict(os.environ, {'PROMETHEUS_MULTIPROC_DIR': str(file)}):
                with self.assertRaises(FileExistsError):
                    initialize_multiprocess_storage()
            self.assertEqual(file.read_text(), 'keep')

    def test_unconfigured_entrypoint_executes_without_metrics_files(self):
        cases = ({}, {'PROMETHEUS_MULTIPROC_DIR': ''},
                 {'PROMETHEUS_MULTIPROC_DIR': '   '}, {'prometheus_multiproc_dir': ''})
        child = ("from serving_metrics import ServingMetrics; "
                 "m=ServingMetrics(); "
                 "m.observe_request('/internal/recommendations', 200, 0.01, "
                 "{'is_fallback': True, 'fallback_reason': 'no_session', 'payload': {'source': 'web'}}); "
                 "print(m.render()[0].decode(), end='')")
        for overrides in cases:
            with self.subTest(overrides=overrides), tempfile.TemporaryDirectory() as temporary:
                environment = {key: value for key, value in os.environ.items()
                               if key.lower() != 'prometheus_multiproc_dir'}
                environment.update(overrides)
                environment['PYTHONPATH'] = os.pathsep.join(
                    [str(Path(__file__).resolve().parent), environment.get('PYTHONPATH', '')])
                result = subprocess.run(
                    [sys.executable, '-m', 'serving_metrics', sys.executable, '-c', child],
                    cwd=temporary, env=environment, capture_output=True, text=True,
                    check=True, timeout=10,
                )
                self.assertIn('rec_api_recommendation_fallbacks_total{reason="no_session"} 1.0',
                              result.stdout)
                self.assertEqual(list(Path(temporary).iterdir()), [])

    @unittest.skipUnless(os.name == 'posix', 'Linux container directory lease')
    def test_lowercase_environment_uses_the_same_directory_lease(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            stale = directory / 'counter_1.db'
            stale.write_text('previous process')
            with patch.dict(os.environ, {'prometheus_multiproc_dir': temporary}, clear=True):
                with initialize_multiprocess_storage():
                    self.assertFalse(stale.exists())
                    with self.assertRaisesRegex(RuntimeError, 'already owned'):
                        initialize_multiprocess_storage()

    def test_defined_load_causes_have_separate_bounded_series(self):
        # prometheus_client chooses its value backend at import time. Isolate
        # this single-process case from the surrounding multiprocess suite.
        environment = {key: value for key, value in os.environ.items()
                       if key.lower() != 'prometheus_multiproc_dir'}
        child = """from serving_metrics import ServingMetrics
metrics = ServingMetrics()
for reason in ('no_session', 'overloaded', 'rank_budget', 'unbounded-user-input'):
    metrics.observe_request('/internal/recommendations', 200, 0.01,
        {'is_fallback': True, 'fallback_reason': reason, 'payload': {'source': 'web'}})
print(metrics.render()[0].decode(), end='')
"""
        result = subprocess.run([sys.executable, '-c', child], cwd=Path(__file__).resolve().parent,
                                env=environment, capture_output=True, text=True, check=True, timeout=10)
        values = {sample.labels['reason']: sample.value
                  for family in text_string_to_metric_families(result.stdout)
                  for sample in family.samples if sample.name == 'rec_api_recommendation_fallbacks_total'}
        self.assertEqual(values, {'no_session': 1, 'overloaded': 1, 'rank_budget': 1, 'other': 1})
