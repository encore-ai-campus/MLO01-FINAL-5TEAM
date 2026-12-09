"""Contract tests use real files/process termination without Spark or Kafka."""
import argparse
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

DATA06 = Path(__file__).resolve().parents[1] / 'data06'
sys.path.insert(0, str(DATA06))
from feedback_storage import ENVIRONMENT, pin_feedback_storage


class FeedbackContractAtomicTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / 'run-a'
        self.env = patch.dict(os.environ, {ENVIRONMENT: ''})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_inspect_missing_contract_does_not_create_anything(self):
        pin_feedback_storage(self.root, 'wrong-inspection-topic', create=False)
        self.assertFalse(self.root.exists())
        expected = pin_feedback_storage(self.root, 'correct-ingest-topic')
        self.assertEqual(expected['topic'], 'correct-ingest-topic')
        self.assertEqual(json.loads(self.contract.read_text('utf-8')), expected)

    @property
    def contract(self):
        return self.root / 'feedback-storage-contract.json'

    def test_inspect_existing_contract_checks_without_writing(self):
        pin_feedback_storage(self.root, 'topic-a')
        before = self.contract.read_bytes(), self.contract.stat().st_mtime_ns
        pin_feedback_storage(self.root, 'topic-a', create=False)
        with self.assertRaises(ValueError):
            pin_feedback_storage(self.root, 'topic-b', create=False)
        self.assertEqual(before, (self.contract.read_bytes(), self.contract.stat().st_mtime_ns))

    def child(self, injection):
        source = "import sys,os,json\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nimport feedback_storage as m\n" + injection + "\nm.pin_feedback_storage(Path(sys.argv[2]),'topic-a')\n"
        result = subprocess.run([sys.executable, '-c', source, str(DATA06), str(self.root)],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 73, result.stderr)

    def test_actual_process_exit_during_partial_write_then_restart(self):
        self.child("def broken(value,f,**kw):\n f.write('{\"format_version\":'); f.flush(); os.fsync(f.fileno()); os._exit(73)\nm.json.dump=broken")
        self.assertFalse(self.contract.exists())
        # A hard kill can leave an unpublished .tmp; readers must ignore it.
        self.assertTrue(list(self.root.glob('.feedback-storage-*.tmp')))
        pin_feedback_storage(self.root, 'ignored-inspect-topic', create=False)
        expected = pin_feedback_storage(self.root, 'topic-a')
        self.assertEqual(json.loads(self.contract.read_text('utf-8')), expected)

    def test_actual_process_exit_after_publish_leaves_complete_contract(self):
        self.child("original=m.os.link\ndef stopped(src,dst):\n original(src,dst); os._exit(73)\nm.os.link=stopped")
        before = self.contract.read_bytes()
        self.assertEqual(json.loads(before)['topic'], 'topic-a')
        pin_feedback_storage(self.root, 'topic-a')
        self.assertEqual(self.contract.read_bytes(), before)

    def test_write_exception_cleans_temporary_file(self):
        with patch('feedback_storage.json.dump', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                pin_feedback_storage(self.root, 'topic-a')
        self.assertFalse(self.contract.exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_concurrent_different_contract_is_not_overwritten(self):
        original = os.link
        def race(src, dst):
            competing = json.loads(Path(src).read_text('utf-8'))
            competing['topic'] = 'other-writer'
            Path(dst).write_text(json.dumps(competing), encoding='utf-8')
            original(src, dst)
        with patch('feedback_storage.os.link', side_effect=race):
            with self.assertRaises(ValueError):
                pin_feedback_storage(self.root, 'topic-a')
        self.assertEqual(json.loads(self.contract.read_text('utf-8'))['topic'], 'other-writer')

    def test_main_inspect_then_ingest_uses_correct_contract_mode(self):
        # Execute the actual main() body without importing Spark. Only external
        # Spark/ingest/inspect calls are stubs; contract and filesystem are real.
        tree = ast.parse((DATA06 / 'feedback.py').read_text('utf-8'))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        factory, inspect, ingest = Mock(), Mock(), Mock()
        space = dict(argparse=argparse, re=re,
                     Path=lambda _: Path(self.directory.name),
                     pin_feedback_storage=pin_feedback_storage,
                     spark_session=factory, inspect=inspect, ingest=ingest)
        exec(compile(ast.Module(body=[main], type_ignores=[]), 'feedback.py', 'exec'), space)
        actual_root = Path(self.directory.name) / 'feedback' / 'run-a'
        for stage, topic in [('inspect', 'wrong-topic'), ('ingest', 'topic-a')]:
            with patch.object(sys, 'argv', ['feedback', '--feedback-stage', stage,
                                          '--run-id', 'run-a', '--topic', topic]):
                space['main']()
            if stage == 'inspect':
                self.assertFalse(actual_root.exists())
        inspect.assert_called_once()
        ingest.assert_called_once()
        self.assertEqual(json.loads((actual_root / self.contract.name).read_text('utf-8'))['topic'], 'topic-a')


if __name__ == '__main__':
    unittest.main()
