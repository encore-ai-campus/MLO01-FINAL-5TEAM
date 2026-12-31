"""No remote lifecycle calls. Exercise the task boundary and independent worker receipt."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch


class TaskChecks(TestCase):
    def setUp(self):
        from ml.llm import tracked_cycle
        self.job = tracked_cycle
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.task = self.job.Training(self.root, self.root, self.root / "catalog.csv", "a" * 64, "b" * 64)

    def test_no_registration_after_failure(self):
        with patch.object(self.job, "run_local", side_effect=TimeoutError), patch.object(self.job, "register") as add:
            with self.assertRaises(TimeoutError):
                self.job.submit(self.task, Mock(), "1", "model")
            add.assert_not_called()

    def test_inconsistent_score_blocked(self):
        with patch.object(self.job, "run_local", return_value=({}, self.root)), patch.object(
                self.job, "confirm", side_effect=ValueError), patch.object(self.job, "register") as add:
            with self.assertRaises(ValueError):
                self.job.submit(self.task, Mock(), "1", "model")
            add.assert_not_called()
