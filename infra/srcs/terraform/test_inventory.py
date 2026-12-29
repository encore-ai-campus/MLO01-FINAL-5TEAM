"""Check #432 inventory handoff offline without writing a real inventory."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.inventory import inventory

BACKUP = {"bucket": "example-pgbackrest", "region": "ap-northeast-2"}
JUMP = "192.0.2.50"


def nodes():
    return {
        name: {
            "role": role,
            "subnet_id": "subnet-fixture",
            "expected_vcpus": 2,
            "expected_memory_gib": 8,
            "private_ip": f"192.0.2.{i}",
        }
        for i, (name, role) in enumerate(
            (
                ("postgresql-01", "primary"),
                ("postgresql-02", "replicas"),
                ("kafka-01", "kafka"),
            ),
            1,
        )
    }


class InventoryTests(unittest.TestCase):
    def test_only_postgresql_receives_backup_location(self):
        baseline = inventory("cloud", nodes(), JUMP)
        baseline["all"]["children"]["cloud"]["children"]["postgresql"]["vars"].update(
            cloud_pgbackrest_bucket=BACKUP["bucket"],
            cloud_pgbackrest_region=BACKUP["region"],
        )
        actual = inventory(
            "cloud", nodes(), JUMP, pgbackrest={**BACKUP, "unexpected": True}
        )
        self.assertEqual(actual, baseline)

    def test_hybrid_ignores_cloud_backup(self):
        self.assertEqual(
            inventory("hybrid", {}, JUMP, BACKUP), inventory("hybrid", {}, JUMP)
        )

    def test_malformed_location_is_rejected(self):
        for bad in (
            {},
            False,
            {**BACKUP, "region": "wrong"},
            {**BACKUP, "bucket": "bad/path"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                inventory("cloud", nodes(), JUMP, bad)

    def _run_cli(self, payload, *args):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            root = Path(tmp)
            script = root / "terraform/scripts/inventory.py"
            script.parent.mkdir(parents=True)
            shutil.copyfile(Path(__file__).parent / "scripts/inventory.py", script)
            target = root / "ansible/inventories/cloud/hosts.generated.json"
            target.parent.mkdir(parents=True)
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(script),
                    "cloud",
                    json.dumps({"public_ip": JUMP}),
                    *args,
                ],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                check=True,
                timeout=10,
            )
            return json.loads(target.read_text(encoding="utf8"))

    def test_cli_null_keeps_legacy_inventory(self):
        payload = {"instances": {"value": nodes()}, "pgbackrest": {"value": None}}
        self.assertEqual(self._run_cli(payload, "--outputs"), self._run_cli(nodes()))

    def test_cli_omitted_output_keeps_legacy_inventory(self):
        payload = {"instances": {"value": nodes()}}
        self.assertEqual(self._run_cli(payload, "--outputs"), self._run_cli(nodes()))

    def test_cli_forwards_terraform_output(self):
        payload = {
            "instances": {"value": nodes()},
            "pgbackrest": {"value": BACKUP},
            "storage": {"value": {"bucket": "example-application-data"}},
        }
        result = self._run_cli(payload, "--outputs")
        pg = result["all"]["children"]["cloud"]["children"]["postgresql"]
        self.assertEqual(pg["vars"]["cloud_pgbackrest_bucket"], BACKUP["bucket"])
        self.assertEqual(pg["vars"]["cloud_pgbackrest_region"], BACKUP["region"])
        self.assertFalse(any(k.startswith("backup_s3_") for k in pg["vars"]))
