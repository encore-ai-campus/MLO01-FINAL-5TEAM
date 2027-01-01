import json
import os
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from test_release import ARGO
import config_release as deploy
import config_review as review

main = deploy.main
cd = deploy.cd


class ConfigRelease(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.folder / "review.git"
        self.repo.mkdir()
        self.dev = "a"*40
        self.git = main.git
        self.git(self.repo, "init", "--bare")
        self.env = dict(os.environ, BUILD_NUMBER="17", CD_DISCORD_PRIMARY_APPROVER_ID="12345678901234567",
                        CD_DISCORD_GUILD_ID="42", CD_DISCORD_CHANNEL_ID="43", CD_CONFIG_APPLY_ENABLED="true",
                        CD_APPLY_ENABLED="true", CD_DISCORD_APPROVAL_ENABLED="true", CD_GITOPS_ENABLED="true")
        self.enterContext(patch.object(os, "environ", self.env))
        self.enterContext(patch.object(review.approval, "OUT", self.folder))
        self.pushes = []
        self.events = []
        self.mode = ""
        self.checks = 0
        self.base = self.save("main", 3)
        self.head = self.base
        self.save("config-review", 4)
        self.proposal = self.save("config-review", 5)
        for target, name, options in [
            (main.external_refs, "guard", {}),
            (deploy.configmap_recovery, "preflight", {}),
            (main, "git", dict(side_effect=self.transport)),
            (main.pending_cd, "dev", dict(return_value=self.dev)),
            (main.policy_checks, "enforce", dict(return_value="ALLOW")),
            (main, "check_app", dict(return_value="uid")),
            (cd, "remote", dict(side_effect=AssertionError("offline only"))),
            (cd, "swap", {}), (cd, "admission", {}), (cd, "rendered_images", {}),
            (cd, "capture_recovery", dict(return_value={"frontend": "same-image"})),
            (cd, "verify", dict(side_effect=self.verify)),
            (cd, "audit", dict(side_effect=lambda app, event, **kw: self.events.append(event)))]:
            self.enterContext(patch.object(target, name, **options))

    def save(self, branch, maximum):
        src = self.folder / "src"
        app = src/"apps/frontend"
        app.mkdir(parents=True, exist_ok=True)
        (src/"migration").mkdir(exist_ok=True)
        (src/"migration/README.md").write_text("fixture")
        (app/"kustomization.yaml").write_text("resources: [hpa.yaml]\n")
        (app/"hpa.yaml").write_text("apiVersion: autoscaling/v2\nkind: HorizontalPodAutoscaler\n"
            "metadata: {name: frontend}\nspec: {minReplicas: 2, maxReplicas: %d}\n" % maximum)
        self.git(src, "--git-dir", str(self.repo), "--work-tree", str(src), "add", ".")
        tree = self.git(self.repo, "write-tree")
        parent = [] if branch == "main" else ["-p", self.git(self.repo, "rev-parse", "HEAD")]
        commit = self.git(self.repo, "-c", "user.name=fixture", "-c", "user.email=test@example.org",
                          "commit-tree", tree, *parent, "-m", branch)
        self.git(self.repo, "update-ref", "HEAD", commit)
        self.git(self.repo, "update-ref", "refs/remotes/origin/"+branch, commit)
        return commit

    def transport(self, repo, *args, **kw):
        if args[0] == "ls-remote":
            refs = self.head + " refs/heads/main"
            if len(args) == 5:
                self.checks += 1
                ref = "b"*40 if self.mode == "stale" and self.checks == 2 else self.proposal
                refs += "\n" + ref + " refs/heads/config-review"
            return refs
        if args[0] == "push":
            ref, branch = args[2].split(":")
            self.assertEqual(branch, "refs/heads/main")
            self.assertEqual(self.git(repo, "rev-parse", ref+"^"), self.head)
            self.head = self.git(repo, "rev-parse", ref)
            self.pushes.append(self.head)
            return ""
        if repo == Path.cwd():
            return self.dev
        self.assertNotIn(args[0], ("fetch", "clone", "pull"))
        return self.git(repo, *args, **kw)

    def verify(self, app, refs, prior=None, **kw):
        if self.pushes and prior is None and self.mode in ("fail", "concurrent"):
            if self.mode == "concurrent":
                self.head = "c"*40
            raise RuntimeError("probe failed")
        return {"frontend": "same-image"}

    def approve(self):
        review.record(self.repo, self.dev, self.folder, False)
        plan, binding = review.approval.load_request(self.folder)
        receipt = dict(binding, decision="approve", user_id=12345678901234567, guild_id=42,
                       channel_id=43, build="17", time=datetime.now(timezone.utc).isoformat())
        (self.folder/"discord-approval.json").write_text(json.dumps(receipt))
        review.record(self.repo, self.dev, self.folder, True)
        return plan

    def run_release(self):
        deploy.promote(self.repo, self.folder, self.folder, "offline")

    def test_exact_tree(self):
        self.approve()
        self.run_release()
        deploy.configmap_recovery.preflight.assert_called_once()
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(self.git(self.repo, "rev-parse", self.head+"^{tree}"),
                         self.git(self.repo, "rev-parse", self.proposal+"^{tree}"))
        self.assertIn("release-complete", self.events)
        self.assertEqual(cd.swap.call_count, 2)

    def test_restore(self):
        self.approve()
        self.mode = "fail"
        with self.assertRaises(main.Recovered):
            self.run_release()
        self.assertEqual(len(self.pushes), 2)
        self.assertEqual(self.git(self.repo, "rev-parse", self.head+"^{tree}"),
                         self.git(self.repo, "rev-parse", self.base+"^{tree}"))
        self.assertIn("gitops-restored", self.events)
        self.assertEqual(cd.swap.call_count, 2)

    def test_concurrent_update_retains_lock(self):
        self.approve()
        self.mode = "concurrent"
        with self.assertRaisesRegex(RuntimeError, "requires review"):
            self.run_release()
        self.assertEqual(len(self.pushes), 1)
        self.assertIn("lock-retained", self.events)

    def test_changed_proposal_under_lock(self):
        self.approve()
        self.mode = "stale"
        with self.assertRaisesRegex(RuntimeError, "refs changed"):
            self.run_release()
        self.assertFalse(self.pushes)
        self.assertEqual(cd.swap.call_count, 2)

    def test_review_only_is_not_release(self):
        self.env["CD_CONFIG_APPLY_ENABLED"] = "false"
        self.assertEqual(self.approve()["kind"], "config-review")
        self.env["CD_CONFIG_APPLY_ENABLED"] = "true"
        with self.assertRaisesRegex(RuntimeError, "candidate changed"):
            self.run_release()
        self.assertFalse(self.pushes)

    def test_missing_reference_prevents_write(self):
        self.approve()
        main.external_refs.guard.side_effect = RuntimeError("missing reference")
        with self.assertRaisesRegex(RuntimeError, "missing reference"):
            self.run_release()
        self.assertFalse(self.pushes)
        main.external_refs.guard.assert_called_once()
        self.assertEqual(main.external_refs.guard.call_args.args[-1], self.proposal)
        self.assertEqual(cd.swap.call_count, 2)

    def test_wrong_argo_source_blocks_config_before_lock(self):
        self.approve()
        main.check_app.side_effect = RuntimeError("unexpected source")
        with self.assertRaisesRegex(RuntimeError, "unexpected source"):
            self.run_release()
        main.check_app.assert_called_once_with(cd, "frontend", self.base)
        cd.swap.assert_not_called()
        self.assertFalse(self.pushes)

    def test_policy_wait(self):
        self.approve()
        main.policy_checks.enforce.side_effect = main.policy_checks.Deferred("busy")
        with self.assertRaises(main.policy_checks.Deferred):
            self.run_release()
        self.assertFalse(self.pushes)
        cd.swap.assert_not_called()
