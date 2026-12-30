"""Offline checks for the approved frontend and cloud-only migration."""
from pathlib import Path
import unittest
from unittest.mock import Mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


class MigrationTests(unittest.TestCase):
    def test_cloud_only(self):
        for name in ("onprem", "hybrid", "hybrid-link"):
            self.assertNotIn("cloud_django", (ROOT / f"playbooks/{name}.yml").read_text(encoding="utf8"))
        setup = (ROOT / "playbooks/cloud-setup.yml").read_text(encoding="utf8")
        self.assertLess(setup.index("cloud-app-config.yml"), setup.index("cloud-django.yml"))

    def test_reject_wrong_target_before_migration(self):
        from migrate_cloud import check_target
        for error in range(6):
            fields = [True] * 6
            fields[error] = False
            cursor = Mock()
            cursor.fetchone.return_value = fields
            with self.assertRaises(RuntimeError):
                check_target(cursor)

    def test_no_partial_migration_on_obsolete_image(self):
        from migrate_cloud import check_release
        required = ("store", "0010_test_payment_order")
        with self.assertRaises(RuntimeError):
            check_release({}, {"check_payment_schema"})
        with self.assertRaises(RuntimeError):
            check_release({required}, set())
        check_release({required}, {"check_payment_schema"})

    def test_job_lifetime_and_access(self):
        template = (HERE.parent / "templates/job.yml.j2").read_text(encoding="utf8")
        for field in ("backoffLimit: 0", "automountServiceAccountToken: false", "activeDeadlineSeconds:",
                      "restartPolicy: Never", "frontend-env", "team5-dockerhub"):
            self.assertIn(field, template)
        self.assertNotIn("serviceAccountName:", template)
