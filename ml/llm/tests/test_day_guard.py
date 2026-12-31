"""No network, Redis or model. Full product checks run in day_guard_checks."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock


class GuardTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.send = Mock(return_value={"published": True, "generated": 1})
        self.read = Mock(side_effect=[None, "a" * 64, "a" * 64])

    def submit(self, fingerprint="b" * 64):
        from ml.llm.day_guard import publish_once
        return publish_once(self.root, "c" * 64, fingerprint, self.read, self.send)

    def test_repeat_uses_verified_first_result(self):
        self.submit()
        self.assertEqual(self.submit(), {"published": False, "generated": 1})
        self.send.assert_called_once()

    def test_uncertain_result_blocks_retry(self):
        self.send.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.submit()
        with self.assertRaises(RuntimeError):
            self.submit()
        self.send.assert_called_once()

    def test_changed_input_never_reuses_same_day(self):
        self.submit()
        with self.assertRaises(RuntimeError):
            self.submit("d" * 64)
        self.send.assert_called_once()

    def test_lost_publication_blocks_retry(self):
        self.read.side_effect = [None, "a" * 64, None]
        self.submit()
        with self.assertRaises(RuntimeError):
            self.submit()
        self.send.assert_called_once()

    def test_existing_publication_without_receipt_blocks_call(self):
        self.read.side_effect = ["a" * 64]
        with self.assertRaises(RuntimeError):
            self.submit()
        self.send.assert_not_called()

    def test_competing_attempt_cannot_start(self):
        def race():
            with self.assertRaises(RuntimeError):
                self.submit()
            return {"published": True, "generated": 1}

        self.send.side_effect = race
        self.submit()
        self.send.assert_called_once()
