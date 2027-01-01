"""Offline contract checks for the signed PGDG archive fallback."""
import unittest
from pathlib import Path

import yaml


ROLE = Path(__file__).resolve().parents[1] / "roles/cloud_postgresql_apps"


class CloudVector(unittest.TestCase):
    def test_pin_and_fallback(self):
        values = yaml.safe_load((ROLE / "vars/main.yml").read_text(encoding="utf-8"))
        self.assertEqual(values["app_vector_version"], "0.8.7-1.pgdg24.04+1")
        self.assertEqual(values["app_vector_sha256"], "a4a428204f05aa18092ecbfc9eb04b2a7fb2d3cead796106b4d662bfe2ee49f1")
        tasks = yaml.safe_load((ROLE / "tasks/package.yml").read_text(encoding="utf-8"))
        fetch, = [t for t in tasks if "ansible.builtin.get_url" in t]
        self.assertIn("app_vector_sha256", fetch["ansible.builtin.get_url"]["checksum"])
        self.assertIn("app_vector.rc == 1", str(fetch["when"]))
        self.assertIn("app_archive", str(fetch["when"]))
        self.assertEqual(fetch["tags"], "preflight")
        install, = [t for t in tasks if "ansible.builtin.apt" in t]
        self.assertIn("app_archive", install["ansible.builtin.apt"]["deb"])
        self.assertEqual(install["ansible.builtin.apt"]["policy_rc_d"], 101)
        self.assertNotIn("verify", install.get("tags", []))
