"""Offline tests. No VM, real Patroni API or systemd calls."""

import fcntl
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import failback as fb


class ReturnTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.enterContext(patch.object(fb, "STATE", root / "state"))
        self.enterContext(patch.object(fb, "LOCK", root / "lock"))
        self.send = self.enterContext(patch.object(fb.HTTP, "open"))
        self.send.return_value.__enter__.return_value.status = 200
        self.policy = dict(node="pg3", preferred="pg1", members={"pg1": "10.0.0.1", "pg3": "10.0.0.3",
                           "pg2": "10.0.0.2"}, system="123", stable=300, cooldown=1800, backup=True)
        base = dict(database_system_identifier="123", timeline=3, postmaster_start_time="start")
        self.primary = dict(base, role="primary", patroni={"name": "pg3"})
        self.replica = dict(base, role="replica", quorum_standby=True, patroni={"name": "pg1"}, replication_state="streaming")
        self.cluster = {"members": [
            dict(name=n, host=ip, role="leader" if n == "pg3" else "quorum_standby",
                 state="running" if n == "pg3" else "streaming") for n, ip in self.policy["members"].items()]}
        self.sql = dict(safe=True, archiving=True, ready={"pg1": "10.0.0.1"})
        self.backup = {"status": {"code": 0, "lock": {"backup": {"held": False}}},
                       "db": [{"id": 1, "system-id": 123}], "backup": [{"type": "full", "database": {"id": 1}}]}
        self.enterContext(patch.object(fb, "read", side_effect={
            fb.LOCAL + "/primary": self.primary, fb.LOCAL + "/cluster": self.cluster,
            "http://10.0.0.1:8008/replica": self.replica}.__getitem__))
        self.enterContext(patch.object(fb, "command", side_effect=lambda cmd:
                          [self.backup] if cmd[0] == "pgbackrest" else self.sql))

    def wait_window(self):
        for stamp in range(1000, 1300, 30):
            fb.evaluate(self.policy, stamp)
        self.send.assert_not_called()

    def test_stable_once_and_cooldown(self):
        self.wait_window()
        fb.evaluate(self.policy, 1300)
        fb.evaluate(self.policy, 1330)
        self.send.assert_called_once()
        request = self.send.call_args.args[0]
        self.assertEqual(request.full_url, fb.LOCAL + "/switchover")
        self.assertEqual(json.loads(request.data), {"leader": "pg3", "candidate": "pg1"})

    def test_backup_holds_lock(self):
        self.wait_window()
        with fb.LOCK.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            fb.evaluate(self.policy, 1300)
        fb.evaluate(self.policy, 1330)
        self.send.assert_not_called()

    def test_backup_checks(self):
        self.backup["status"]["lock"]["backup"]["held"] = True
        self.assertIsNone(fb.probe(self.policy))
        self.backup["status"]["lock"]["backup"]["held"] = False
        self.backup["db"][0]["system-id"] = 456
        self.assertIsNone(fb.probe(self.policy))
        self.backup["db"][0]["system-id"] = 123
        self.sql["archiving"] = False
        self.assertIsNone(fb.probe(self.policy))

    def test_replication_break_resets_window(self):
        self.wait_window()
        self.sql["ready"] = None
        fb.evaluate(self.policy, 1300)
        self.sql["ready"] = {"pg1": "10.0.0.1"}
        fb.evaluate(self.policy, 1330)
        self.send.assert_not_called()

    def test_no_stale_observations(self):
        self.wait_window()
        fb.evaluate(self.policy, 1500)
        self.replica["postmaster_start_time"] = "later"
        fb.evaluate(self.policy, 1530)
        self.send.assert_not_called()
        self.assertEqual(json.loads(fb.STATE.read_text())["since"], 1530)

    def test_no_unhealthy_or_unmanaged_target(self):
        for field, value in (("pause", True), ("scheduled_switchover", {"at": "later"})):
            with patch.dict(self.cluster, {field: value}):
                self.assertIsNone(fb.probe(self.policy))
        for field, value in (("quorum_standby", False), ("timeline", 5), ("database_system_identifier", "456"),
                             ("pending_restart", True), ("tags", {"nofailover": True})):
            with patch.dict(self.replica, {field: value}):
                self.assertIsNone(fb.probe(self.policy))
        self.cluster["members"].pop()
        self.assertIsNone(fb.probe(self.policy))

    def test_preferred_already_leading(self):
        self.policy["node"] = "pg1"
        self.assertIsNone(fb.probe(self.policy))

    def test_recheck_before_switch(self):
        self.wait_window()
        with patch.object(fb, "probe", side_effect=[fb.probe(self.policy), None]):
            fb.evaluate(self.policy, 1300)
        self.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
