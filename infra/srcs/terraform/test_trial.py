"""No live AWS calls, state, or Terraform in trial tests."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.trial import Trial
from test_identity_bridge import binding_outputs


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".cache")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cfg = {
            "CLOUD_FRONTEND_IMAGE": "seonghyeonjo2/final-project:web-sha-abcdef0@sha256:"
            + "a" * 64,
            "AWS_PROFILE": "fixture",
            "TF_VAR_account_id": "123456789012",
            "TF_VAR_data_bucket": "test-storage",
            "TF_VAR_ami_id": "test",
            "TF_VAR_key_name": "test",
            "TF_VAR_vpc_cidr": "10.30.0.0/16",
            "TF_VAR_admin_cidr": "8.8.8.8/32",
        }
        self.state = {}
        self.ops = []
        self.changes = []
        self.n = 0
        self.iam_fixture = binding_outputs(bucket="test-storage")
        self.binding = self.iam_fixture["storage"]["oidc_binding"]
        self.pgbackrest = {
            "bucket": "team5-shop-cloud-pgbackrest",
            "region": "ap-northeast-2",
        }
        for name, func in [
            ("scripts.trial.run_stack", self.stack),
            ("builtins.print", lambda *a, **kw: None),
            ("builtins.input", lambda *a: "down-" + self.t.mode),
        ]:
            p = patch(name, func)
            p.start()
            self.addCleanup(p.stop)
        guard = patch("scripts.trial.ensure_account")
        self.account_guard = guard.start()
        self.addCleanup(guard.stop)
        self.open_trial()

    def open_trial(self, mode="cloud"):
        self.t = Trial(mode, self.cfg)
        self.t.path = self.tmp / self.t.path
        self.t.inspect = lambda s: self.state.get(s, (None, {}))
        self.t.bucket_exists = lambda name: "storage" in self.state
        self.t.load()

    def stack(self, action, stack, *extra):
        self.ops.append((action, stack))
        if action not in ("apply", "destroy"):
            return
        self.changes.append((action, stack, *extra))
        if action == "destroy":
            del self.state[stack]
            return
        self.n += 1
        outputs = {}
        if stack == "storage":
            outputs = {
                "data_bucket": "test-storage",
                "pgbackrest": self.pgbackrest,
                "oidc_binding": self.binding if "attach" in extra else None,
            }
        if stack == "cloud":
            outputs = {
                "storage": {"bucket": "test-storage"},
                "pgbackrest": self.pgbackrest,
                "instances": {
                    "control-plane": {
                        "role": "controlplane",
                        "instance_type": "c5a.xlarge",
                    }
                },
            }
        if stack in ("oidc", "identity"):
            outputs = self.iam_fixture[stack]
        self.state[stack] = (str(self.n), outputs)

    def test_missing_frontend_blocks_before_apply(self):
        self.cfg.pop("CLOUD_FRONTEND_IMAGE")
        with self.assertRaisesRegex(ValueError, "CLOUD_FRONTEND_IMAGE"):
            self.t.up(False, False)
        self.assertEqual(self.changes, [])

    def test_cycle(self):
        self.t.up(False, False)
        self.assertIn(("render", "cloud"), self.ops)
        self.assertIn(("inventory", "cloud"), self.ops)
        self.assertIn(("apply", "storage", "--oidc", "attach"), self.changes)
        self.changes.clear()
        self.t.load()
        self.t.up(False, False)
        self.assertFalse(self.changes)
        self.t.down(False)
        self.assertEqual(
            self.changes,
            [
                ("destroy", "cloud"),
                ("destroy", "bastion"),
                ("destroy", "network"),
            ],
        )
        self.assertEqual(set(self.state), {"storage", "oidc"})
        self.assertFalse(self.t.owned)

    def test_independent(self):
        for stack in ["network", "bastion", "storage"]:
            self.stack("apply", stack)
        self.t.load()
        self.t.up(False, False)
        self.t.down(False)
        self.assertEqual(set(self.state), {"network", "bastion", "storage", "oidc"})

    def test_hybrid(self):
        self.open_trial("hybrid")
        self.t.up(False, True)
        self.assertEqual(set(self.state), {"network", "hybrid"})
        self.assertNotIn(("render", "cloud"), self.ops)
        self.state["cloud"] = ("external", {})
        self.t.down(False)
        self.assertEqual(set(self.state), {"network", "cloud"})

    def test_preview(self):
        self.t.up(True, False)
        self.t.down(True)
        self.assertFalse(self.ops)

    def cli_sizes(self, *args):
        from scripts.trial import main

        with (
            patch("sys.argv", ["trial", *args]),
            patch("scripts.trial.settings", return_value=self.cfg.copy()),
            patch("scripts.trial.Trial.execute") as execute,
            patch.dict(os.environ, {}, clear=True),
        ):
            main()
            execute.assert_called_once()
            return os.environ.get("TF_VAR_sizes")

    def test_small_only_for_one_cloud_up(self):
        sizes = self.cli_sizes("up", "--mode", "cloud", "--size", "small")
        self.assertEqual(sizes, self.cli_sizes("up", "--preview", "--size", "small"))
        self.assertEqual(
            {
                k: (v["instance_type"], v["root_gib"])
                for k, v in json.loads(sizes).items()
            },
            {
                "controlplane": ("t3a.medium", 30),
                "workers": ("t3a.medium", 50),
                "primary": ("t3a.medium", 50),
                "replicas": ("t3a.small", 50),
                "kafka": ("t3a.small", 50),
            },
        )
        self.assertIsNone(self.cli_sizes("up"))

    def test_size_option_rejects_other_actions_and_modes(self):
        for args in [("down",), ("setup",), ("up", "--mode", "hybrid")]:
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.cli_sizes(*args, "--size", "small")

    def test_small_preserves_custom_sizes_for_next_run(self):
        self.cfg["TF_VAR_sizes"] = "custom"
        self.assertNotEqual(self.cli_sizes("up", "--size", "small"), "custom")
        self.assertEqual(self.cli_sizes("up"), "custom")

    def test_existing_cloud_does_not_silently_reuse_different_size(self):
        self.t.up(False, False)
        self.cfg["TF_VAR_sizes"] = self.cli_sizes("up", "--size", "small")
        self.t.load()
        self.ops.clear()
        for preview in [True, False]:
            with self.assertRaisesRegex(SystemExit, "size mismatch"):
                self.t.up(preview, False)
        self.assertFalse(self.ops)

    def test_small_reuse_and_teardown_without_size_flag(self):
        self.cfg["TF_VAR_sizes"] = self.cli_sizes("up", "--size", "small")
        self.t.up(False, False)
        self.state["cloud"][1]["instances"]["control-plane"]["instance_type"] = (
            "t3a.medium"
        )
        self.t.load()
        self.changes.clear()
        self.t.up(False, False)
        self.assertFalse(self.changes)
        del self.cfg["TF_VAR_sizes"]
        with self.assertRaisesRegex(SystemExit, "size mismatch"):
            self.t.up(True, False)
        self.t.down(False)
        self.assertEqual(set(self.state), {"storage", "oidc"})

    def test_missing_sizes_do_not_authorize_reuse(self):
        self.t.up(False, False)
        del self.state["cloud"][1]["instances"]
        self.t.load()
        with self.assertRaisesRegex(SystemExit, "missing Cloud instance outputs"):
            self.t.up(True, False)

    def test_missing_cidr(self):
        self.cfg.pop("TF_VAR_admin_cidr")
        with self.assertRaises(SystemExit):
            self.t.up(False, False)
        self.assertFalse(self.ops)

    def test_drift(self):
        self.t.up(False, True)
        self.state["network"] = ("other", {})
        with self.assertRaises(SystemExit):
            self.t.load()

    def test_approval(self):
        self.t.up(False, True)
        self.changes.clear()
        with patch("builtins.input", return_value="no"), self.assertRaises(SystemExit):
            self.t.down(False)
        self.assertFalse(self.changes)

    def test_setup_preview(self):
        with patch("scripts.trial.aws", return_value={"Account": "123456789012"}):
            self.t.execute(
                SimpleNamespace(action="setup", preview=True, identity=False)
            )
        self.assertFalse(self.ops)

    def test_ownership_after_failure(self):
        def fail(action, stack, *extra):
            if stack == "cloud":
                raise RuntimeError
            self.stack(action, stack, *extra)

        with patch("scripts.trial.run_stack", fail), self.assertRaises(RuntimeError):
            self.t.up(False, False)
        self.assertEqual(set(self.t.owned), {"network", "bastion"})
        self.t.load()
        self.t.up(False, False)
        self.assertEqual(self.changes.count(("apply", "network")), 1)

    def test_shared_bastion(self):
        self.t.up(False, False)
        self.state["hybrid"] = ("external", {})
        self.t.down(False)
        self.assertEqual(set(self.t.owned), {"bastion", "network"})
        del self.state["hybrid"]
        self.t.load()
        self.t.down(False)
        self.assertFalse(self.t.owned)

    def test_foreign_oac(self):
        self.stack("apply", "storage", "--oidc", "attach")
        self.t.load()
        with self.assertRaises(SystemExit):
            self.t.up(False, True)

    def test_external_storage(self):
        self.t.bucket_exists = lambda _: True
        with self.assertRaises(SystemExit):
            self.t.up(False, True)
        self.assertFalse(self.ops)

    def test_external_backup_never_adopted(self):
        self.t.bucket_exists = lambda name: name == "team5-shop-cloud-pgbackrest"
        with self.assertRaisesRegex(SystemExit, "pgBackRest"):
            self.t.up(False, False)
        self.assertFalse(self.ops)

    def test_wrong_region_backup_stops_before_workload(self):
        self.t.foundation(False)
        self.state["storage"][1]["pgbackrest"] = {
            **self.pgbackrest,
            "region": "us-east-1",
        }
        self.t.load()
        self.changes.clear()
        with self.assertRaisesRegex(SystemExit, "pgBackRest storage mismatch"):
            self.t.up(False, False)
        self.assertFalse(self.changes)

    def test_missing_profile_stops_reuse_but_allows_down(self):
        self.t.up(False, False)
        del self.state["cloud"][1]["pgbackrest"]
        self.t.load()
        with self.assertRaisesRegex(SystemExit, "pgBackRest profile"):
            self.t.up(True, False)
        self.t.down(False)
        self.assertEqual(self.state["storage"][1]["pgbackrest"], self.pgbackrest)

    def test_legacy_storage_adds_backup_before_cloud(self):
        self.stack("apply", "storage")
        self.state["storage"][1].pop("pgbackrest", None)
        self.t.bucket_exists = lambda name: name == self.cfg["TF_VAR_data_bucket"]
        self.t.load()
        self.changes.clear()
        self.t.up(True, False)
        self.assertFalse(self.changes)
        self.t.up(False, False)
        self.assertEqual(self.changes[0], ("apply", "storage"))
        self.t.down(False)
        self.assertEqual(
            self.state["storage"][1]["pgbackrest"],
            {"bucket": "team5-shop-cloud-pgbackrest", "region": "ap-northeast-2"},
        )

    def test_dependent_identity(self):
        self.t.up(False, False)
        self.state["identity"] = ("independent", {})
        self.t.load()
        self.t.down(False)
        self.assertEqual(set(self.state), {"storage", "identity", "oidc"})

    def test_wrong_account(self):
        with (
            patch("scripts.trial.aws", return_value={"Account": "000000000000"}),
            self.assertRaises(SystemExit),
        ):
            self.t.execute(SimpleNamespace(action="setup", preview=False))
        self.assertFalse(self.ops)

    def test_state_hash(self):
        state = self.tmp / "network" / "terraform.tfstate"
        state.parent.mkdir()
        with patch("scripts.local_state.ROOT", self.tmp):
            self.assertIsNone(self.t.version("network"))
            state.write_text('{"version":4,"resources":[]}')
            before = self.t.version("network")
            self.assertEqual(len(before), 64)
            state.write_text('{"version":4,"resources":[],"serial":2}')
            self.assertNotEqual(before, self.t.version("network"))

    def test_lock(self):
        directory = self.tmp / "network"
        directory.mkdir()
        (directory / ".terraform.tfstate.lock.info").touch()
        with patch("scripts.local_state.ROOT", self.tmp), self.assertRaises(SystemExit):
            self.t.version("network")

    def test_backup_without_state(self):
        directory = self.tmp / "network"
        directory.mkdir()
        (directory / "terraform.tfstate.backup").touch()
        with patch("scripts.local_state.ROOT", self.tmp), self.assertRaises(SystemExit):
            self.t.version("network")

    def test_hybrid_no_setup_or_data(self):
        self.cfg.pop("TF_VAR_data_bucket")
        self.cfg.pop("TF_VAR_admin_cidr")
        self.open_trial("hybrid")
        with patch(
            "scripts.trial.aws", return_value={"Account": "123456789012"}
        ) as query:
            self.t.execute(
                SimpleNamespace(
                    action="up", preview=False, identity=False, no_bastion=True
                )
            )
        query.assert_called_once_with("fixture", "sts", "get-caller-identity")
        self.account_guard.assert_called_once_with("123456789012", create=True)
        self.assertEqual(self.changes, [("apply", "network"), ("apply", "hybrid")])
        self.open_trial("hybrid")
        self.assertEqual(set(self.t.owned), {"network", "hybrid"})

    def test_hybrid_setup_preview(self):
        self.open_trial("hybrid")
        with patch(
            "scripts.trial.aws", return_value={"Account": "123456789012"}
        ) as query:
            self.t.execute(
                SimpleNamespace(action="setup", preview=True, identity=False)
            )
        query.assert_called_once_with("fixture", "sts", "get-caller-identity")
        self.account_guard.assert_called_once_with("123456789012", create=False)
        self.assertFalse(self.ops)
        self.assertFalse(self.t.path.exists())

    def test_cli_with_fixture(self):
        import shutil
        import subprocess
        import sys

        if not sys.platform.startswith("linux"):
            self.skipTest("Linux flock fixture")
        root = self.tmp.resolve()
        (root / "scripts").mkdir()
        for f in (
            "infra.sh",
            "scripts/trial.py",
            "scripts/power.py",
            "scripts/doctor.py",
            "scripts/identity_bridge.py",
            "scripts/pgbackrest.py",
            "scripts/sizes.py",
            "scripts/local_state.py",
        ):
            shutil.copy(f, root / f)
        (root / ".env").write_text("".join(f"{k}={v}\n" for k, v in self.cfg.items()))
        (root / "aws").write_text("""#!/usr/bin/env bash
set -eu
case "$*" in
  *get-caller-identity*"--output text"*|*"--output text"*get-caller-identity*) echo 123456789012 ;;
  *get-caller-identity*) echo '{"Account":"123456789012"}' ;;
  *) exit 12 ;;
esac
""")
        (root / "terraform").write_text("""#!/usr/bin/env bash
set -eu
stack=${1##*/}
case "$stack" in network|hybrid) ;; *) exit 14 ;; esac
folder="states/$stack"
state="$folder/terraform.tfstate"
case "$2" in
  init) mkdir -p "$folder" ;;
  state)
      if [[ -f $state ]] && grep -q 'fixture' "$state"; then echo fixture; fi ;;
  output) echo '{}' ;;
  apply)
      echo '{"version":4,"resources":[{"mode":"managed","type":"fake","name":"fixture","instances":[{}]}]}' > "$state" ;;
  destroy)
      cp "$state" "$state.backup"
      echo '{"version":4,"resources":[]}' > "$state" ;;
  *) exit 13 ;;
esac
""")
        for f in ("aws", "terraform"):
            (root / f).chmod(0o700)
        env = {
            "PATH": str(root) + ":/usr/bin:/bin",
            "HOME": str(root),
            "TMPDIR": str(root),
        }
        for action, answers in (("up", ""), ("down", "down-hybrid\nhybrid\nnetwork\n")):
            cmd = ["bash", "infra.sh", action, "--mode", "hybrid"]
            if action == "up":
                cmd.append("--no-bastion")
            # A terminal delivers one confirmation line at a time to Python and Bash.
            master, slave = os.openpty()
            try:
                if answers:
                    os.write(master, answers.encode())
                result = subprocess.run(
                    cmd,
                    cwd=root,
                    env=env,
                    stdin=slave,
                    text=True,
                    capture_output=True,
                    timeout=25,
                    check=False,
                )
            finally:
                os.close(master)
                os.close(slave)
            self.assertEqual(result.returncode, 0, result.stderr)
        for stack in ("network", "hybrid"):
            state = root / "states" / stack / "terraform.tfstate"
            self.assertIn('"resources":[]', state.read_text())
            self.assertIn("fixture", state.with_suffix(".tfstate.backup").read_text())
        self.assertEqual((root / "states/trials/hybrid.json").read_text().strip(), "{}")
        self.assertFalse((root / "states/storage").exists())

    def test_identity_second_pass(self):
        with self.assertRaises(SystemExit):
            self.t.up(False, True, True)
        self.assertFalse(self.ops)
        self.t.up(False, True)
        self.cfg.update(
            TF_VAR_identity_services='["delta-loader"]',
            TF_VAR_identity_scope='{"run":"run-1","trial":"trial-1"}',
        )
        self.t.up(False, True, True)
        self.assertNotIn("identity", self.t.owned)
        self.changes.clear()
        self.t.down(False)
        self.assertEqual(set(self.state), {"storage", "oidc", "identity"})
        self.assertEqual(self.changes, [("destroy", "cloud"), ("destroy", "network")])
        self.t.load()
        self.changes.clear()
        self.t.up(False, True, True)
        self.assertEqual(self.changes, [("apply", "network"), ("apply", "cloud")])

    def test_setup_without_compute(self):
        with patch("scripts.trial.aws", return_value={"Account": "123456789012"}):
            self.t.execute(
                SimpleNamespace(action="setup", preview=False, identity=False)
            )
        self.assertEqual(
            self.changes,
            [
                ("apply", "storage"),
                ("apply", "oidc"),
                ("apply", "storage", "--oidc", "attach"),
            ],
        )
        self.assertFalse(self.t.owned)

    def test_setup_identity_renders_for_existing_trial_only_after_approval(self):
        self.t.up(False, False)
        self.cfg.update(
            TF_VAR_identity_services='["delta-loader"]',
            TF_VAR_identity_scope='{"run":"run-1","trial":"trial-1"}',
        )
        self.ops.clear()
        with patch("scripts.trial.aws", return_value={"Account": "123456789012"}):
            args = SimpleNamespace(action="setup", preview=True, identity=True)
            self.t.execute(args)
            self.assertFalse(self.ops)
            args.preview = False
            self.t.execute(args)
        self.assertEqual(self.ops, [("apply", "identity"), ("render", "cloud")])

    def test_mismatched_provider(self):
        self.t.up(False, True)
        self.state["identity"] = ("foreign", {"provider_arn": "wrong"})
        self.t.load()
        with self.assertRaises(SystemExit):
            self.t.up(False, True)
