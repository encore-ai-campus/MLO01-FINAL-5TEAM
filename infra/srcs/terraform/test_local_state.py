import json
import os
import tempfile
import unittest
from pathlib import Path

ACCOUNT = "123456789012"


class BackendConfig(unittest.TestCase):
    def test_all_stacks_use_their_own_local_files(self):
        stacks = {
            "hybrid",
            "cloud",
            "network",
            "bastion",
            "storage",
            "oidc",
            "identity",
        }
        self.assertEqual(
            {p.parent.name for p in Path("environments").glob("*/main.tf")}, stacks
        )
        for stack in stacks:
            config = Path(f"environments/{stack}/settings.tf").read_text()
            self.assertIn('backend "local"', config)
            self.assertIn(f'"../../states/{stack}/terraform.tfstate"', config)
            self.assertNotIn('backend "s3"', config)


class LocalState(unittest.TestCase):
    def setUp(self):
        from scripts import local_state

        self.local = local_state
        Path(".cache").mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=Path(".cache").resolve())
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.file = Path("states/hybrid/terraform.tfstate")

    def fixture(self, resources):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps({"version": 4, "resources": resources}))

    def test_read_only_does_not_create(self):
        self.local.ensure_account(ACCOUNT)
        self.assertFalse(self.local.active("hybrid"))
        self.assertFalse(Path("states").exists())

    def test_account_is_bound_before_use(self):
        self.local.ensure_account(ACCOUNT, create=True)
        self.assertEqual(Path("states/account_id").read_text().strip(), ACCOUNT)
        with self.assertRaises(SystemExit):
            self.local.ensure_account("000000000000", create=True)

    def test_unmarked_state_is_never_adopted(self):
        self.fixture([])
        with self.assertRaises(SystemExit):
            self.local.ensure_account(ACCOUNT, create=True)

    def test_no_orphaned_backup(self):
        self.fixture([])
        self.file.rename(self.file.with_suffix(".tfstate.backup"))
        with self.assertRaises(SystemExit):
            self.local.active("hybrid")

    def test_reject_lock(self):
        self.fixture([])
        self.file.with_name(".terraform.tfstate.lock.info").touch()
        with self.assertRaises(SystemExit):
            self.local.state_file("hybrid")

    def test_reject_broken_state(self):
        self.fixture([])
        self.file.write_text("{")
        with self.assertRaises(SystemExit):
            self.local.state_file("hybrid")

    def test_only_managed_instances_block_teardown(self):
        self.fixture([{"mode": "data", "instances": [{}]}])
        self.assertFalse(self.local.active("hybrid"))
        self.fixture([{"mode": "managed", "instances": [{}]}])
        self.assertTrue(self.local.active("hybrid"))

    def test_non_stack_path_rejected(self):
        with self.assertRaises(SystemExit):
            self.local.state_file("../other")
