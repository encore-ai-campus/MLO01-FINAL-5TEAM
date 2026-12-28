"""Offline checks for the existing #283 checkpoint and order state."""
import json
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1] / "srcs/kubernetes/overlays/replay-283-1218"
NS = "replay-283-1218"
RUN = "nov-full-20261212"
STATE = f"/state/split/{RUN}/"
EXPORT = f"/var/lib/team5/{NS}/work/split/spark-pvc-283/{RUN}/"


class ReplayDecisionTest(unittest.TestCase):
    def setUp(self):
        self.deployment = yaml.safe_load((ROOT / "decision.yaml").read_bytes())
        self.pod = self.deployment["spec"]["template"]["spec"]
        self.driver, = self.pod["containers"]
        self.volumes = {item["name"]: item for item in self.pod["volumes"]}
        self.mounts = self.driver["volumeMounts"]

    def test_only_trial_writer(self):
        overlay = yaml.safe_load((ROOT / "kustomization.yaml").read_bytes())
        self.assertCountEqual(overlay["resources"], ["decision.yaml", "decision-pins.yaml", "decision-nfs.yaml"])
        self.assertEqual(self.deployment["metadata"], {"namespace": NS, "name": "spark-decision-283"})
        spec = self.deployment["spec"]
        self.assertEqual((spec["replicas"], spec["strategy"]["type"]), (1, "Recreate"))
        self.assertEqual(self.pod["nodeSelector"], {"kubernetes.io/hostname": "k8s-02"})
        self.assertEqual(self.driver["args"][:2], ["--master", "local[2]"])
        self.assertEqual(self.driver["envFrom"], [{"configMapRef": {"name": "data-run-283"}}])
        self.assertEqual({k for k, v in self.volumes.items() if "persistentVolumeClaim" in v},
                         {"checkpoint", "order"})

    def test_existing_nfs_paths_and_bindings(self):
        docs = list(yaml.safe_load_all((ROOT / "decision-nfs.yaml").read_bytes()))
        self.assertEqual(len(docs), 4)
        objects = {(d["kind"], d["metadata"]["name"]): d for d in docs}
        for role, directory, size in (("checkpoint", "decision-spark-checkpoint", "1Gi"),
                                      ("order", "key-order-v1", "128Mi")):
            claim = f"decision-283-k02-{role}"
            pvc = objects["PersistentVolumeClaim", claim]
            self.assertEqual(pvc["metadata"]["namespace"], NS)
            self.assertEqual(self.volumes[role]["persistentVolumeClaim"]["claimName"], claim)
            self.assertIn({"name": role, "mountPath": STATE + directory}, self.mounts)
            self.assertEqual(pvc["spec"]["volumeName"], f"{NS}-{claim}")
            pv = objects["PersistentVolume", f"{NS}-{claim}"]["spec"]
            self.assertEqual(pv["claimRef"], {"name": claim, "namespace": NS})
            self.assertEqual(pv["persistentVolumeReclaimPolicy"], "Retain")
            self.assertEqual(pv["nfs"], {"server": "${DECISION_283_NFS_SERVER}", "path": EXPORT + directory})
            self.assertCountEqual(pv["mountOptions"], ["nfsvers=4.1", "hard", "proto=tcp"])
            self.assertEqual(pv["capacity"]["storage"], size)
            self.assertEqual(pvc["spec"]["resources"]["requests"]["storage"], size)
            for spec in (pv, pvc["spec"]):
                self.assertEqual(spec["storageClassName"], "")
                self.assertEqual(spec["accessModes"], ["ReadWriteMany"])

    def test_pins_are_read_only_and_match_checkpoint(self):
        pins = yaml.safe_load((ROOT / "decision-pins.yaml").read_bytes())
        self.assertTrue(pins["immutable"])
        self.assertEqual(pins["metadata"]["namespace"], NS)
        self.assertEqual(pins["metadata"]["name"], self.volumes["pins"]["configMap"]["name"])
        location = "decision-spark-checkpoint.location.json"
        contract = "decision-spark-contract.json"
        self.assertCountEqual(pins["data"], [location, contract])
        self.assertEqual(json.loads(pins["data"][location]),
                         {"namespace": "split", "checkpoint": STATE + "decision-spark-checkpoint"})
        self.assertEqual(json.loads(pins["data"][contract]),
                         [f"{NS}-behavior", f"{NS}-refined", 60, "keyed-prior-batch-clock-v8-event-owner",
                          None, False, 10800, "atomic"])
        for key in (location, contract):
            self.assertIn({"name": "pins", "readOnly": True, "mountPath": STATE + key, "subPath": key},
                          self.mounts)
