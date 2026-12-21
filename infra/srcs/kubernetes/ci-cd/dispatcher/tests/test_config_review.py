from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_release import ARGO
import config_review as review


class ConfigReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.app = self.repo / "apps/frontend"
        self.app.mkdir(parents=True)
        (self.repo / "migration").mkdir()
        (self.repo / "migration/README.md").write_text("fixture")
        self.k = self.app / "kustomization.yaml"
        self.k.write_text("resources: [service.yaml]\nconfigMapGenerator:\n- name: frontend-runtime\n  literals: [TIMEOUT=3]\n")
        self.resource = self.app / "service.yaml"
        self.resource.write_text("apiVersion: v1\nkind: ConfigMap\nmetadata: {name: frontend-nginx}\ndata: {timeout: '3'}\n")
        review.git(self.repo, "init")
        self.save("main")
        self.k.write_text(self.k.read_text().replace("=3", "=4"))
        self.save("config-review")

    def save(self, branch):
        review.git(self.repo, "add", ".")
        review.git(self.repo, "-c", "user.name=offline", "-c", "user.email=test@example.invalid",
                   "-c", "core.hooksPath=" + os.devnull, "-c", "commit.gpgsign=false", "commit", "-qm", branch)
        review.git(self.repo, "update-ref", "refs/remotes/origin/" + branch, "HEAD")

    def test_approval(self):
        with patch.object(os, "environ", dict(os.environ, BUILD_NUMBER="17", CD_DISCORD_PRIMARY_APPROVER_ID="12345678901234567",
                        CD_DISCORD_GUILD_ID="42", CD_DISCORD_CHANNEL_ID="43")):
            review.record(self.repo, "a"*40, self.root, False)
            plan, binding = review.approval.load_request(self.root)
            self.assertEqual(list(plan["applications"]), ["frontend"])
            self.assertNotIn("TIMEOUT", str(plan))
            receipt = dict(binding, decision="approve", user_id=12345678901234567, guild_id=42, channel_id=43,
                           build="17", time=datetime.now(timezone.utc).isoformat())
            for change in ({"decision": "reject"}, {"decision": "expired"}, {"user_id": 2}, {"channel_id": 1},
                           {"plan_sha256": "bad"}, {"build": "16"}, {}):
                (self.root/"discord-approval.json").write_text(json.dumps(receipt | change))
                if change:
                    with self.assertRaises(ValueError):
                        review.record(self.repo, "a"*40, self.root, True)
                    self.assertFalse((self.root/"config-approved.json").exists())
                else:
                    review.record(self.repo, "a"*40, self.root, True)
                    self.assertTrue((self.root/"config-approved.json").exists())

    def test_stale(self):
        review.record(self.repo, "a"*40, self.root, False)
        self.resource.write_text(self.resource.read_text().replace("'3'", "'5'"))
        self.save("config-review")
        with self.assertRaisesRegex(ValueError, "review changed"):
            review.record(self.repo, "a"*40, self.root, True)
        self.save_main_ref()
        with self.assertRaises(ValueError):
            review.review(self.repo, "a"*40)

    def save_main_ref(self):
        review.git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    def test_rejected_sources(self):
        for raw in ("bad: [", "kind: Secret", "kind: ConfigMap\nkind: ConfigMap",
                    "resources: [https://example.invalid]", "resources: [../outside]"):
            self.k.write_text(raw)
            self.save("config-review")
            with self.assertRaises((ValueError, review.yaml.YAMLError)):
                review.review(self.repo, "a"*40)

    def test_protected(self):
        for value in ("image", "TOKEN", "ML_TRAINING_GIT_COMMIT"):
            self.resource.write_text(self.resource.read_text().rsplit("data:", 1)[0] + "data: {" + value + ": 'abc'}\n")
            self.save("config-review")
            with self.assertRaises(ValueError):
                review.review(self.repo, "a"*40)
        (self.repo/"other.yaml").write_text("kind: Secret")
        self.save("config-review")
        with self.assertRaises(ValueError):
            review.review(self.repo, "a"*40)

    def test_resource_and_image(self):
        key = ("apps/v1", "Deployment", "", "backend")
        container = {"image": "api-v1", "resources": {"requests": {"memory": "1.6Gi"}}}
        docs = {key: {"spec": {"template": {"spec": {"containers": [container]}}}}}
        baseline = review.protected(docs)
        container["resources"]["requests"]["memory"] = "2Gi"
        self.assertEqual(baseline, review.protected(docs))
        container["image"] = "api-v2"
        self.assertNotEqual(baseline, review.protected(docs))

    def test_job_approval_before_write(self):
        job = (ARGO/"config-review/Jenkinsfile").read_text(encoding="utf8")
        self.assertIn("CD_CONFIG_APPLY_ENABLED", job)
        for token in ("argocd-deploy", "main-write", "config_release.py"):
            self.assertLess(job.index("config_review.py verify"), job.index(token))
        for token in ("git push", "kubectl apply", "rollout.py"):
            self.assertNotIn(token, job)
        self.assertLess(job.index("config_review.py prepare"), job.index("discord_approval.py request"))
        self.assertLess(job.index("discord_approval.py request"), job.index("config_review.py verify"))
