"""Exercise the real launcher in a private directory with fake AWS and Terraform."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ACCOUNT = "123456789012"
ACTIVE = '{"version":4,"resources":[{"mode":"managed","instances":[{}]}]}'
AWS = """#!/bin/bash
[[ "$*" == *"sts get-caller-identity"* ]] || exit 90
if [[ "$*" == *"--output text"* ]]; then echo 123456789012
else echo '{"Account":"123456789012"}'; fi
"""
TERRAFORM = """#!/bin/bash
set -eu
stack=${1##*/}
state="states/$stack/terraform.tfstate"
case "$2" in
  init) ;;
  state) if grep -q managed "$state"; then echo fixture; fi ;;
  output)
    case "$stack:${4:-}" in
      cloud:) echo '{"storage":{"value":{"bucket":"fixture-shop"}}}' ;;
      bastion:bastion)
        if grep -q serial "$state"; then echo '{"public_ip":"192.0.2.50"}'
        else echo '{"public_ip":"192.0.2.40"}'; fi ;;
      *) echo '{}' ;;
    esac ;;
  destroy)
    case "${RESULT:-ok}" in
      fail) exit 12 ;;
      partial) exit 0 ;;
      missing) mv "$state" "$state.backup"; exit 0 ;;
    esac
    cp "$state" "$state.backup"
    echo '{"version":4,"resources":[]}' > "$state" ;;
  apply)
    [[ $stack == bastion ]]
    echo '{"version":4,"serial":3,"resources":[{"mode":"managed","instances":[{}]}]}' > "$state" ;;
  *) exit 91 ;;
esac
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "WSL/Linux launcher uses flock")
class BastionLifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "terraform"
        self.root.mkdir()
        self.inventory = (
            self.root.parent / "ansible/inventories/hybrid/hosts.generated.json"
        )
        self.inventory.parent.mkdir(parents=True)
        shutil.copy("infra.sh", self.root)
        (self.root / "scripts").mkdir()
        for script in Path("scripts").glob("*.py"):
            shutil.copy(script, self.root / "scripts")
        for name, body in (("aws", AWS), ("terraform", TERRAFORM)):
            executable = self.root / name
            executable.write_text(body)
            executable.chmod(0o700)
        self.states = self.root / "states"
        (self.states / "trials").mkdir(parents=True)
        (self.states / "account_id").write_text(ACCOUNT)

    def seed(self, mode):
        owned = {}
        for stack in ("network", "bastion", mode):
            state = self.states / stack / "terraform.tfstate"
            state.parent.mkdir()
            state.write_text(ACTIVE)
            owned[stack] = hashlib.sha256(state.read_bytes()).hexdigest()
        self.record = self.states / "trials" / f"{mode}.json"
        self.record.write_text(json.dumps(owned))
        self.bastion = self.states / "bastion/terraform.tfstate"
        return owned

    def launch(self, *args, answer="", result="ok", success=True):
        env = {
            "PATH": f"{self.root}:/usr/bin:/bin",
            "HOME": str(self.root),
            "TMPDIR": str(self.root),
            "AWS_PROFILE": "fixture",
            "TF_VAR_account_id": ACCOUNT,
            "TF_VAR_admin_cidr": "8.8.8.8/32",
            "TF_VAR_key_name": "fixture",
            "TF_VAR_ami_id": "fixture",
            "TF_VAR_data_bucket": "fixture-shop",
            "RESULT": result,
        }
        # A terminal delivers one approval at a time to Python and its Bash children.
        master, slave = os.openpty()
        try:
            if answer:
                os.write(master, answer.encode())
            run = subprocess.run(
                ["bash", "infra.sh", *args],
                cwd=self.root,
                env=env,
                stdin=slave,
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(run.returncode == 0, success, run.stderr + run.stdout)
        return run.stdout

    def test_independently_recreated_bastion_and_its_network_survive_cloud_down(self):
        owned = self.seed("cloud")
        self.launch("destroy", "--mode", "bastion", answer="bastion\n")
        self.launch("apply", "--mode", "bastion")
        before = self.record.read_bytes()
        plan = self.launch("down", "--mode", "cloud", "--preview")
        self.assertEqual(self.record.read_bytes(), before)
        del owned["bastion"]
        self.assertEqual(json.loads(before), owned)
        self.assertIn("DESTROY cloud", plan)
        self.assertNotIn("DESTROY bastion", plan)
        self.assertNotIn("DESTROY network", plan)
        self.assertIn("KEEP shared network", plan)
        replacement = self.bastion.read_bytes()
        self.launch("down", answer="down-cloud\ncloud\n")
        self.assertEqual(self.bastion.read_bytes(), replacement)
        self.assertEqual(set(json.loads(self.record.read_bytes())), {"network"})
        self.launch("destroy", "--mode", "bastion", answer="bastion\n")
        self.assertIn("DESTROY network", self.launch("down", "--preview"))

    def test_deleted_bastion_does_not_block_hybrid_or_get_destroyed_twice(self):
        self.seed("hybrid")
        self.launch("destroy", "--mode", "bastion", answer="bastion\n")
        plan = self.launch("down", "--mode", "hybrid", "--preview")
        self.assertIn("DESTROY hybrid", plan)
        self.assertIn("DESTROY network", plan)
        self.assertNotIn("DESTROY bastion", plan)
        up = self.launch("up", "--mode", "hybrid", "--preview")
        self.assertIn("CREATE bastion", up)
        self.assertIn("REUSE hybrid", up)

    def test_hybrid_reuses_independent_replacement_and_refreshes_proxyjump(self):
        self.seed("hybrid")
        self.launch("inventory", "--mode", "hybrid")
        self.assertIn("ubuntu@192.0.2.40", self.inventory.read_text())
        self.launch("destroy", "--mode", "bastion", answer="bastion\n")
        self.launch("apply", "--mode", "bastion")
        up = self.launch("up", "--mode", "hybrid")
        self.assertIn("REUSE bastion", up)
        self.assertIn("ubuntu@192.0.2.50", self.inventory.read_text())
        self.assertNotIn("ubuntu@192.0.2.40", self.inventory.read_text())
        self.launch("down", "--mode", "hybrid", answer="down-hybrid\nhybrid\n")
        self.assertIn("managed", self.bastion.read_text())
        self.assertEqual(set(json.loads(self.record.read_bytes())), {"network"})

    def test_bastion_recreated_by_up_is_owned_and_removed_by_down(self):
        self.seed("hybrid")
        self.launch("destroy", "--mode", "bastion", answer="bastion\n")
        self.launch("up", "--mode", "hybrid", "--no-bastion")
        self.assertNotIn("bastion", json.loads(self.record.read_bytes()))
        self.launch("up", "--mode", "hybrid")
        self.assertEqual(
            json.loads(self.record.read_bytes())["bastion"],
            hashlib.sha256(self.bastion.read_bytes()).hexdigest(),
        )
        self.launch(
            "down", "--mode", "hybrid", answer="down-hybrid\nhybrid\nbastion\nnetwork\n"
        )
        self.assertEqual(json.loads(self.record.read_bytes()), {})
        self.assertEqual(json.loads(self.bastion.read_bytes())["resources"], [])

    def test_cancel_failure_or_incomplete_destroy_never_releases_ownership(self):
        self.seed("hybrid")
        before = self.record.read_bytes()
        for answer, result in [
            ("no\n", "ok"),
            ("bastion\n", "fail"),
            ("bastion\n", "partial"),
            ("bastion\n", "missing"),
        ]:
            with self.subTest(answer=answer, result=result):
                self.launch(
                    "destroy",
                    "--mode",
                    "bastion",
                    answer=answer,
                    result=result,
                    success=False,
                )
                self.assertEqual(before, self.record.read_bytes())

    def test_unexplained_bastion_change_still_blocks_cleanup(self):
        self.seed("cloud")
        before = self.record.read_bytes()
        self.bastion.write_text(ACTIVE + "\n")
        self.launch("down", "--preview", success=False)
        self.launch("destroy", "--mode", "bastion", answer="bastion\n", success=False)
        self.assertEqual(self.bastion.read_text(), ACTIVE + "\n")
        self.assertEqual(before, self.record.read_bytes())

    def test_shared_bastion_release_only_updates_the_owning_trial(self):
        self.seed("hybrid")
        cloud = self.states / "cloud/terraform.tfstate"
        cloud.parent.mkdir()
        cloud.write_text(ACTIVE)
        other = self.states / "trials/cloud.json"
        before = json.dumps({"cloud": hashlib.sha256(cloud.read_bytes()).hexdigest()})
        other.write_text(before)
        self.launch("destroy", "--mode", "bastion", answer="bastion\n")
        self.assertEqual(other.read_text(), before)
        plan = self.launch("down", "--mode", "hybrid", "--preview")
        self.assertIn("KEEP shared network", plan)
        self.assertNotIn("DESTROY network", plan)

    def test_ambiguous_owner_stops_before_destroy(self):
        owned = self.seed("cloud")
        other = self.states / "trials/hybrid.json"
        for record in ("{", json.dumps({"bastion": owned["bastion"]})):
            with self.subTest(record=record):
                other.write_text(record)
                self.launch(
                    "destroy", "--mode", "bastion", answer="bastion\n", success=False
                )
                self.assertEqual(self.bastion.read_text(), ACTIVE)
                self.assertEqual(json.loads(self.record.read_bytes()), owned)
                self.assertEqual(other.read_text(), record)
