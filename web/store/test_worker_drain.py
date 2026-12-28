"""Test the cart worker drain gate with no live DB or Redis connection."""
from pathlib import Path
import tempfile
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from store.management.commands import run_cart_worker as command


class CartWorkerDrainTests(SimpleTestCase):
    def test_finishes_the_active_action_and_resumes_after_cancel(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        started, finished, stop, next_claim = Event(), Event(), Event(), Event()
        seen = []
        errors = []

        def process():
            seen.append('claim')
            if len(seen) == 1:
                started.set()
                if not finished.wait(3):
                    raise RuntimeError('Fixture did not release work')
                return True
            next_claim.set()
            stop.set()
            return True

        def run():
            try:
                command.run_worker(stop, root, Mock(), Mock())
            except Exception as exc:
                errors.append(exc)

        with patch.object(command, 'close_old_connections'), patch.object(command, 'process_one', process):
            thread = Thread(target=run, daemon=True)
            thread.start()
            try:
                self.assertTrue(started.wait(3))
                token = '1' * 32
                (root / 'request').write_text(token, encoding='ascii')
                self.assertFalse((root / 'ack').exists())
                finished.set()
                deadline = monotonic() + 3
                while not (root / 'ack').is_file() and monotonic() < deadline:
                    sleep(0.01)
                self.assertEqual((root / 'ack').read_text(encoding='ascii'), token)
                self.assertEqual(seen, ['claim'])
                (root / 'request').unlink()
                self.assertTrue(next_claim.wait(3))
            finally:
                stop.set()
                finished.set()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
        self.assertEqual(seen, ['claim', 'claim'])
