"""Local checks for native cloud storage. No host mounts or kubeconfig required."""

import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch


def nodes():
    return {f"k8s-0{i}": f"10.0.0.{i}" for i in range(1, 5)}


class StorageTests(unittest.TestCase):
    def test_read_full_export_flags_when_exportfs_omits_subtree_check(self):
        import nfs_host
        import storage

        expected = storage.plan(nodes())["exports"]
        table = expected.replace("rw,sync,subtree_check", "rw,sync,wdelay,hide,subtree_check")
        with patch.object(nfs_host.Path, "is_file", return_value=True), \
                patch.object(nfs_host.Path, "read_text", return_value=table):
            nfs_host.check_active(expected, nfs_host.active_exports())
        with self.assertRaises(ValueError):
            nfs_host.check_active(expected, table.replace("subtree_check", "no_subtree_check"))

    def test_only_expected_private_workers(self):
        import storage

        for bad in ({"k8s-01": "203.0.113.1"}, {"k8s-02": "10.0.0.1"}, {"other": "10.0.0.5"},
                    {"k8s-03": "10.0.0.3/24"}, {"k8s-04": "10.0.0.4\n*"}):
            with self.subTest(bad), self.assertRaises(ValueError):
                storage.plan(nodes() | bad)

    def test_exact_exports_and_application_permissions(self):
        import storage

        plan = storage.plan(nodes())
        self.assertEqual(plan["server"], nodes()["k8s-01"])
        exports = [line for line in plan["exports"].splitlines() if not line.startswith("#")]
        self.assertEqual(len(exports), 2)
        for line in exports:
            path, *clients = line.split()
            self.assertIn(path, ("/srv/nfs/airflow-shared", "/srv/nfs/delta-state"))
            self.assertEqual(clients, [ip + "(rw,sync,subtree_check,root_squash)" for ip in nodes().values()])
        dirs = {item["path"]: item for item in plan["directories"]}
        for name, uid, gid, mode in (("airflow-shared", 1000, 1000, "2775"), ("delta-state", 185, 0, "0755")):
            d = dirs["/srv/nfs/" + name]
            self.assertEqual((d["uid"], d["gid"], d["mode"]), (uid, gid, mode))
        self.assertIn("/srv/nfs/delta-state/live-inline-v2-20261214", dirs)

    def test_static_prebound_volumes_only(self):
        import storage

        objects = storage.plan(nodes())["objects"]
        self.assertEqual(len(objects), 4)
        for pv, pvc in zip(objects[:2], objects[2:], strict=True):
            name = pvc["metadata"]["name"]
            size = {"airflow-shared": "10Gi", "delta-state": "9Gi"}[name]
            self.assertEqual(pv["kind"], "PersistentVolume")
            self.assertEqual(pvc["kind"], "PersistentVolumeClaim")
            self.assertEqual(pvc["metadata"]["namespace"], "default")
            self.assertEqual(pv["spec"]["claimRef"], {"name": name, "namespace": "default"})
            self.assertEqual(pvc["spec"]["volumeName"], pv["metadata"]["name"])
            self.assertEqual(pv["spec"]["capacity"]["storage"], size)
            self.assertEqual(pvc["spec"]["resources"]["requests"]["storage"], size)
            self.assertEqual(pv["spec"]["persistentVolumeReclaimPolicy"], "Retain")
            self.assertEqual(pv["spec"]["nfs"], {"server": nodes()["k8s-01"], "path": "/srv/nfs/" + name})
            self.assertEqual(pv["spec"]["mountOptions"], ["nfsvers=4.1", "hard"])
            for obj in (pv, pvc):
                self.assertEqual(obj["spec"]["accessModes"], ["ReadWriteMany"])
                self.assertEqual(obj["spec"]["storageClassName"], "")

    def test_missing_is_create_only_and_repeat_is_empty(self):
        import storage

        expected = storage.plan(nodes())["objects"]
        self.assertEqual(storage.missing(expected, []), expected)
        self.assertEqual(storage.missing(expected, expected[:2]), expected[2:])
        self.assertEqual(storage.missing(expected, expected), [])

    def test_refuse_foreign_changed_or_released_volumes(self):
        import storage

        expected = storage.plan(nodes())["objects"]
        for prop, value in (("nfs", {"server": "other", "path": "/"}), ("persistentVolumeReclaimPolicy", "Delete"),
                            ("storageClassName", "cloud-gp3"), ("accessModes", ["ReadWriteOnce"])):
            live = deepcopy(expected)
            live[0]["spec"][prop] = value
            with self.subTest(prop), self.assertRaises(ValueError):
                storage.missing(expected, live)
        for key, value in (("status", {"phase": "Released"}), ("metadata", {"labels": {}})):
            live = deepcopy(expected)
            live[0].setdefault(key, {}).update(value)
            with self.subTest(key), self.assertRaises(ValueError):
                storage.missing(expected, live)

    def test_bound_claim_identity_must_match(self):
        import storage

        expected = storage.plan(nodes())["objects"]
        live = deepcopy(expected)
        live[0]["spec"]["claimRef"]["uid"] = "first"
        live[0]["status"] = {"phase": "Bound"}
        with self.assertRaises(ValueError):
            storage.missing(expected, live[:2])
        live[2]["metadata"]["uid"] = "second"
        with self.assertRaises(ValueError):
            storage.missing(expected, live)
        live[2]["metadata"]["uid"] = "first"
        self.assertEqual(storage.missing(expected, live), [])

    def test_refuse_same_name_in_other_namespace(self):
        import storage

        expected = storage.plan(nodes())["objects"]
        live = deepcopy(expected)
        live[2]["metadata"]["namespace"] = "another"
        with self.assertRaises(ValueError):
            storage.missing(expected, live)

    def test_no_write_in_verify_or_preflight(self):
        import storage

        expected = storage.plan(nodes())["objects"]
        with patch.object(storage, "kubectl", return_value="") as client:
            self.assertEqual(storage.reconcile(expected, "preflight"), "pending")
            with self.assertRaises(ValueError):
                storage.reconcile(expected, "verify")
        for call in client.call_args_list:
            if call.args[0] != "get":
                self.assertIn("--dry-run=server", call.args)

    def test_server_refuses_symlinks_and_mounts(self):
        import nfs_host

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dir"
            p.symlink_to(tmp)
            with self.assertRaises(ValueError):
                nfs_host.inspect_path(p, os.stat(tmp).st_dev, set())
            p.unlink()
            p.mkdir()
            with self.assertRaises(ValueError):
                nfs_host.inspect_path(p, os.stat(tmp).st_dev, {str(p)})

    def test_resume_only_with_expected_empty_directories_before_first_export(self):
        import nfs_host

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            share = root / "airflow-shared"
            share.mkdir(mode=0o700)
            allowed = {str(root), str(share)}
            device = root.stat().st_dev
            entry = dict(uid=os.getuid(), gid=os.getgid(), mode="0700")
            for path in (root, share):
                self.assertTrue(nfs_host.check_directory(dict(entry, path=str(path)), device, set(), allowed))
            (share / "existing").touch()
            with self.assertRaises(ValueError):
                nfs_host.check_directory(dict(entry, path=str(share)), device, set(), allowed)

    def test_recover_incomplete_export_reload_only_on_install(self):
        import nfs_host
        import storage

        expected = storage.plan(nodes())["exports"]
        partial = expected.splitlines()[0]
        self.assertTrue(nfs_host.needs_reload(expected, partial))
        self.assertFalse(nfs_host.needs_reload(expected, expected))
        with self.assertRaises(ValueError):
            nfs_host.check_active(expected, partial)
        with self.assertRaises(ValueError):
            nfs_host.needs_reload(expected, partial.replace("10.0.0.1", "*"))

    def test_active_exports_cannot_expose_other_paths_or_clients(self):
        import nfs_host
        import storage

        expected = storage.plan(nodes())["exports"]
        nfs_host.check_active(expected, expected)
        for live in (expected.replace("root_squash", "no_root_squash"),
                     expected.replace("subtree_check", "no_subtree_check"),
                     expected.replace("10.0.0.1", "*"), expected + "/ *(rw,sync,subtree_check,root_squash)"):
            with self.subTest(live), self.assertRaises(ValueError):
                nfs_host.check_active(expected, live)

    def test_failed_mount_does_not_write_to_local_path(self):
        import nfs_probe

        with patch.object(nfs_probe.subprocess, "run", side_effect=OSError), self.assertRaises(OSError):
            with nfs_probe.mounted("10.0.0.1:/srv/nfs/airflow-shared"):
                self.fail("the mount failed")
