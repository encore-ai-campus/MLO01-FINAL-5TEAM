"""Offline guard tests for recovery exercises. No PostgreSQL or AWS connection."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import drill


def history():
    entries = [dict(database={"id": 1}, timestamp={"stop": t}, label=str(t)) for t in (10, 20)]
    return [{"db": [{"system-id": 123, "version": "18", "id": 1}], "backup": entries, "name": "team5",
             "status": {"code": 0, "lock": {"backup": {"held": False}}}}]


class RecoveryTests(unittest.TestCase):
    def test_time_requires_timezone_and_past(self):
        for value in ("2022-01-01T00:00:00", "2999-01-01T00:00:00Z", "bad"):
            with self.assertRaises(ValueError):
                drill.recovery_point(value)

    def test_distinguish_immediate_and_earlier_backup(self):
        self.assertEqual(drill.select_backup(history(), "123", None)["label"], "20")
        target = drill.recovery_point("1970-01-01T09:00:15+09:00")
        self.assertEqual(drill.select_backup(history(), "123", target)["label"], "10")
        with self.assertRaises(ValueError):
            drill.select_backup(history(), "123", drill.recovery_point("1970-01-01T00:00:05Z"))

    def test_foreign_or_busy_repository(self):
        with self.assertRaises(ValueError):
            drill.select_backup(history(), "999", None)
        info = history()
        info[0]["status"]["lock"]["backup"]["held"] = True
        with self.assertRaises(ValueError):
            drill.select_backup(info, "123", None)

    def test_space_before_restore(self):
        with tempfile.TemporaryDirectory() as path, patch.object(drill, "run") as run:
            with self.assertRaisesRegex(ValueError, "disk space"):
                drill.restore([], Path(path), {"info": {"size": 2**60}}, None)
            run.assert_not_called()

    def test_discard_production_configuration(self):
        with tempfile.TemporaryDirectory() as path, patch.object(drill, "control_settings", return_value=[]):
            root = Path(path)
            db = root / "db"
            db.mkdir()
            (db / "recovery.signal").touch()
            (db / "postgresql.auto.conf").write_text("primary_conninfo='production'")
            (db / "postgresql.conf").write_text("archive_command='upload'")
            drill.configure(["pgbackrest", "--stanza=team5"], root, "123", None)
            config = (db / "postgresql.conf").read_text()
            self.assertEqual((db / "postgresql.auto.conf").read_text(), "")
            self.assertNotIn("upload", config)
            for required in ("archive_mode=off", "listen_addresses=''", "archive-get", "recovery_target_action=pause"):
                self.assertIn(required, config)
            (db / "standby.signal").touch()
            with self.assertRaises(ValueError):
                drill.configure([], root, "123", None)

    def test_hot_standby_parameter_names(self):
        output = "Database system identifier: 123\n" + "\n".join(f"{key} setting: 100" for key in drill.LIMITS)
        with patch.object(drill, "run", return_value=output):
            result = drill.control_settings(Path("/unused"), "123")
            self.assertIn("max_prepared_transactions=100", result)
            self.assertIn("max_locks_per_transaction=100", result)
            with self.assertRaises(ValueError):
                drill.control_settings(Path("/unused"), "456")


if __name__ == "__main__":
    unittest.main()
