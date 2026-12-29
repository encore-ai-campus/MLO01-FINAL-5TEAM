"""Run with the Ansible controller's Python. No cluster or AWS credentials needed."""

import json
import unittest
from copy import deepcopy

import yaml
from jinja2 import Environment, StrictUndefined

import render


def job():
    names = ["control-plane"] + [f"k8s-0{i}" for i in range(1, 5)]
    names += [f"{role}-0{i}" for role in ("postgresql", "kafka") for i in range(1, 4)]
    targets = []
    for i, name in enumerate(names, 1):
        service = "kubernetes-nodes" if i <= 5 else name.split("-")[0]
        targets.append({"targets": [f"10.40.1.{i}:9100"],
                        "labels": {"host": name, "service": service, "environment": "cloud"}})
    env = Environment(undefined=StrictUndefined)
    env.filters["to_json"] = json.dumps
    path = render.ROOT / "ansible/roles/aws_prometheus/templates/aws-vm.yml.j2"
    return yaml.safe_load(env.from_string(path.read_text("utf-8")).render(aws_monitoring_targets=targets))


class CloudMonitoringTest(unittest.TestCase):
    def setUp(self):
        self.storage = [
            {"apiVersion": "storage.k8s.io/v1", "kind": "StorageClass", "metadata": {"name": "cloud-gp3"},
             "provisioner": "ebs.csi.aws.com", "parameters": {"type": "gp3", "encrypted": "true"},
             "volumeBindingMode": "WaitForFirstConsumer", "reclaimPolicy": "Delete", "allowVolumeExpansion": True},
            {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
             "metadata": {"namespace": "kube-system", "name": "prometheus-data"},
             "spec": {"accessModes": ["ReadWriteOnce"], "storageClassName": "cloud-gp3",
                      "resources": {"requests": {"storage": "5Gi"}}}},
        ]

    def resources(self, jobs):
        items = render.stack(self.storage, jobs)["items"]
        return {(item["kind"], item["metadata"]["name"]): item for item in items}

    def test_cloud_only(self):
        resources = self.resources(job())
        config = resources["ConfigMap", "prometheus-config"]["data"]
        self.assertEqual(yaml.safe_load(config["prometheus.yml"])["scrape_configs"], job())
        self.assertNotIn("onprem-vm", json.dumps(resources["ConfigMap", "grafana-dashboards"]))
        self.assertEqual(len(job()[0]["static_configs"]), 11)
        for service in ("prometheus", "grafana"):
            self.assertEqual(resources["Service", service]["spec"]["type"], "ClusterIP")
            claim = resources["PersistentVolumeClaim", service + "-data"]
            self.assertEqual(claim["spec"]["storageClassName"], "cloud-gp3")
        self.assertFalse(any(kind in ("Secret", "ClusterRole") for kind, _ in resources))

    def test_refuse_wrong_storage(self):
        for field, value in (("provisioner", "other"), ("parameters", {"type": "gp3", "encrypted": "false"})):
            storage = deepcopy(self.storage)
            storage[0][field] = value
            with self.assertRaises(ValueError):
                render.stack(storage, job())
        with self.assertRaises(ValueError):
            render.stack(self.storage + [{"kind": "Secret"}], job())

    def test_reject_invalid_targets(self):
        for endpoint in ("203.0.113.1:9100", "10.40.1.2:9100", "10.40.1.1:22", "127.0.0.1:9100"):
            jobs = job()
            jobs[0]["static_configs"][0]["targets"] = [endpoint]
            with self.assertRaises(ValueError):
                self.resources(jobs)

    def test_configuration_change_rolls_only_prometheus(self):
        jobs = job()
        before = self.resources(jobs)
        jobs[0]["static_configs"][0]["targets"] = ["10.40.1.101:9100"]
        after = self.resources(jobs)
        self.assertNotEqual(before["Deployment", "prometheus"], after["Deployment", "prometheus"])
        self.assertEqual(before["Deployment", "grafana"], after["Deployment", "grafana"])
        self.assertEqual(after, self.resources(jobs))


if __name__ == "__main__":
    unittest.main()
