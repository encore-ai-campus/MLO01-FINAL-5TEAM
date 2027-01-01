"""Exercise bootstrap decisions offline. No SSH, EC2, Vault or service credentials."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
PLAYS = ROOT / "playbooks"


def read(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class CloudBootstrap(unittest.TestCase):
    def test_redis_repository(self):
        tasks = read(ROOT / "roles/redis/tasks/main.yml")
        key, = [task["ansible.builtin.get_url"] for task in tasks if "ansible.builtin.get_url" in task]
        self.assertEqual(key["url"], "https://packages.redis.io/keys/deb")
        self.assertEqual(key["checksum"], "sha256:55a8b326eaac745c3fdf3e3be75d3dde0190464efa02a66e192abefbd545accf")
        repo, = [task["ansible.builtin.apt_repository"] for task in tasks if "ansible.builtin.apt_repository" in task]
        self.assertIn("signed-by=" + key["dest"], repo["repo"])

    @unittest.skipUnless(shutil.which("ansible-playbook"), "Requires ansible-core")
    def test_environment_boundaries(self):
        preflight = read(PLAYS / "preflight.yml")[0]
        sql = read(PLAYS / "postgresql/verify-postgresql.yml")[-1]["tasks"][0]
        tests = [
            "tolerance_pct | float == expected_tolerance",
            "postgresql_proxy_probe_host == (item.0 if inventory_hostname in groups.cloud else expected_probe)",
            "(ansible_ssh_args is defined) == ('cloud' in group_names)",
        ]
        facts = dict(hostname="{{ inventory_hostname }}", processor_vcpus=2, memtotal_mb="{{ measured }}")
        checks = [
            {"ansible.builtin.assert": {"that": tests}, "vars": sql["vars"], "loop": [["db1", "rw"], ["db1", "ro"]]},
            {"ansible.builtin.assert": {"that": [
                "ansible_ssh_args.startswith('-o ControlPath=')",
                "'-F /example/config' in ansible_ssh_args",
                "ansible_ssh_args.split()[1].split('=')[1] | length < 32",
            ]}, "when": "'cloud' in group_names"},
            preflight["tasks"][-1],
        ]
        common = dict(expected_vcpus=2, expected_memory_gib=4, measured=3950,
                      expected_tolerance=5, expected_probe="db2")
        hosts = {
            "cloud": {"db1": dict(measured=3844, expected_tolerance=7, expected_probe="db1",
                                  cloud_pg_validated=True),
                      "db2": dict(expected_memory_gib=2, measured=1911, expected_tolerance=7,
                                  cloud_pg_validated=True),
                      "large": dict(expected_memory_gib=8, measured=8000),
                      "override": dict(preflight_memory_tolerance_pct=3, expected_tolerance=3, measured=4000)},
            "onprem": {"vm": {}}, "hybrid": {"training": {}},
        }
        inv = {"all": {"vars": common, "children": {k: {"hosts": v} for k, v in hosts.items()}}}
        inv["all"]["children"]["postgresql"] = {"hosts": {"db1": {}, "db2": {}}}
        play = dict(hosts="all", gather_facts=False, vars={**preflight["vars"], "ansible_facts": facts}, tasks=checks)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "inventory.yml").write_text(yaml.safe_dump(inv))
            (path / "check.yml").write_text(yaml.safe_dump([play]))
            if (PLAYS / "group_vars").exists():
                shutil.copytree(PLAYS / "group_vars", path / "group_vars")
            env = dict(os.environ, ANSIBLE_SSH_EXECUTABLE="/bin/false", ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"),
                       ANSIBLE_SSH_ARGS="-F /example/config -o ControlPath=/a/long/path/%C")
            result = subprocess.run(["ansible-playbook", "-i", "inventory.yml", "check.yml"],
                                    cwd=path, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-500:])
