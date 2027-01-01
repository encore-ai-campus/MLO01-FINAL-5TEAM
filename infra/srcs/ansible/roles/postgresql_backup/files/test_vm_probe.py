"""Offline checks. Never point the probe at a real PostgreSQL service."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def stanza(code=2, sid=42, backups=None):
    return dict(name="team5", status=dict(code=code), db=[{"id": 1, "system-id": sid}],
                backup=backups or [], cipher="aes-256-cbc")


class VmProbeTests(unittest.TestCase):
    def test_current_package_needs_no_installation(self):
        import vm_probe

        results = ["install ok installed 2.60.1-1.pgdg24.04+1", "pgBackRest 2.60.1"]
        with patch.object(vm_probe, "read", side_effect=results):
            self.assertTrue(vm_probe.installed())

    def test_only_missing_package_and_executable_allow_installation(self):
        import vm_probe

        with patch.object(vm_probe, "read", return_value=""), patch("os.path.lexists", return_value=False):
            self.assertFalse(vm_probe.installed())
        with patch.object(vm_probe, "read", return_value=""), patch("os.path.lexists", return_value=True):
            with self.assertRaises(ValueError):
                vm_probe.installed()

    def test_reject_modified_linked_or_insecure_config_without_writing(self):
        import vm_probe

        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "team5.conf"
        path.write_bytes(b"original")
        expected = hashlib.sha256(path.read_bytes()).hexdigest()
        parent = SimpleNamespace(st_mode=0o40755, st_uid=0)
        info = SimpleNamespace(st_mode=0o100640, st_nlink=1, st_uid=0, st_gid=os.getgid())
        owner = SimpleNamespace(pw_gid=os.getgid())
        with patch.object(vm_probe.pwd, "getpwnam", return_value=owner), patch.object(
            Path, "lstat", side_effect=[parent, info] * 5
        ):
            self.assertTrue(vm_probe.check_config(path, expected))
            with self.assertRaises(ValueError):
                vm_probe.check_config(path, "different")
            for mode, count in ((0o100644, 1), (0o120640, 1), (0o100640, 2)):
                info.st_mode, info.st_nlink = mode, count
                with self.assertRaises(ValueError):
                    vm_probe.check_config(path, expected)
        self.assertEqual(path.read_bytes(), b"original")

    def test_no_backup_is_reported_without_switching_wal_or_starting_a_timer(self):
        import vm_probe

        request = dict(digest="sample", data_dir="/test", archive_command="approved", encrypted=True)
        db = dict(system_id="42", primary=True, pgdata="/test", mode="off", command="(disabled)", library="",
                  other_pending=False, wal_ok=False)
        replies = [json.dumps(db), "install ok installed " + vm_probe.VERSION, "pgBackRest 2.60.1",
                   "archive\nbackup", json.dumps([stanza()]), "inactive", ""]
        with patch.object(vm_probe, "read", side_effect=replies) as cmd, patch.object(
            vm_probe, "check_config", return_value=True
        ), patch.object(vm_probe.shutil, "disk_usage", return_value=SimpleNamespace(free=1024**2)):
            state = vm_probe.inspect(request)
        self.assertEqual(state["repository"], "initialized")
        self.assertEqual(state["mode"], "off")
        self.assertFalse(state["timer_enabled"])
        self.assertEqual([c.args[0][1] for c in cmd.call_args_list if c.args[0][0] == "systemctl"],
                         ["is-active", "is-enabled"])

    def test_empty_repository_is_not_a_backup(self):
        import vm_probe

        self.assertEqual(vm_probe.history([], "42", True), "empty")
        self.assertEqual(vm_probe.history([stanza()], "42", True), "initialized")

    def test_only_successful_full_from_current_database_counts(self):
        import vm_probe

        good = {"type": "full", "database": {"id": 1}, "error": False}
        for entry in (dict(good, error=True), dict(good, type="incr"), dict(good, database={"id": 2})):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                vm_probe.history([stanza(0, backups=[entry])], "42", True)
        self.assertEqual(vm_probe.history([stanza(0, backups=[good])], "42", True), "full")

    def test_no_adoption_of_foreign_unreadable_or_unencrypted_history(self):
        import vm_probe

        for item in (stanza(1), stanza(2, 77), dict(stanza(), cipher="none"), dict(stanza(), name="other"),
                     dict(stanza(), status={"code": 2, "lock": {"backup": {"held": True}}})):
            with self.subTest(item=item), self.assertRaises(ValueError):
                vm_probe.history([item], "42", True)

    def test_version_drift_requires_review(self):
        import vm_probe

        with patch.object(vm_probe, "read", side_effect=["install ok installed 2.59", "pgBackRest 2.59"]):
            with self.assertRaises(ValueError):
                vm_probe.installed()

    def test_probe_uses_only_read_commands_without_log_files(self):
        import vm_probe

        with patch.object(vm_probe, "read", side_effect=["archive\nbackup", json.dumps([stanza()])]) as run:
            self.assertEqual(vm_probe.repository("/tmp/test.conf", "42", True), "initialized")
        self.assertEqual([call.args[0][-1] for call in run.call_args_list], ["repo-ls", "info"])
        for call in run.call_args_list:
            self.assertIn("--log-level-file=off", call.args[0])

    def test_refuse_incomplete_or_unrelated_repository(self):
        import vm_probe

        for listing in ("archive", "backup\narchive\nother"):
            with self.subTest(listing=listing), patch.object(vm_probe, "read", return_value=listing):
                with self.assertRaises(ValueError):
                    vm_probe.repository("/tmp/test.conf", "42", False)

    def test_archive_command_cannot_be_replaced(self):
        import vm_probe

        safe = {"mode": "off", "command": "", "library": "", "other_pending": False}
        vm_probe.check_wal(safe, "approved")
        for patch_ in (dict(command="other"), dict(library="custom"), dict(other_pending=True), dict(mode="always")):
            with self.subTest(patch_), self.assertRaises(ValueError):
                vm_probe.check_wal(safe | patch_, "approved")
