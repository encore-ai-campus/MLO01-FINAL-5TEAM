"""GitOps inputs must not be inferred from legacy dev file presence."""
import sys
from pathlib import Path
import unittest
import tempfile

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


import detect_changes


class PinnedInputs(unittest.TestCase):
    def test_optional_feedback_uses_registered_app(self):
        rules = detect_changes.load_rules()
        args = (['data-pipeline/data06/feedback.py'], rules)
        result = detect_changes.plan(*args, present=set(), gitops_apps={'feedback-bronze-1216': 'apps/feedback'})
        self.assertIn('feedback-bronze-1216', result['cd_candidates']['images']['spark-stream'])
        with self.assertRaisesRegex(ValueError, 'Unregistered GitOps target'):
            detect_changes.plan(*args, present={'infra/srcs/kubernetes/feedback/deployment.yaml'}, gitops_apps={})

    def test_template_rejects_other_source(self):
        import pinned_inputs
        with self.assertRaises(ValueError):
            pinned_inputs.daily('kind: Pod')

    def test_artifacts_bound_to_plan(self):
        import pinned_inputs
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            frozen = pinned_inputs.freeze(root, {'default.conf': b'first'}, 'a'*40)
            self.assertEqual(pinned_inputs.read(root, frozen, 'default.conf', 'a'*40), b'first')
            with self.assertRaises(ValueError):
                pinned_inputs.read(root, frozen, 'default.conf', 'b'*40)
            (root/'default.conf').write_bytes(b'second')
            with self.assertRaises(ValueError):
                pinned_inputs.read(root, frozen, 'default.conf', 'a'*40)

    def test_config_policy_respects_state_and_rollback(self):
        import json
        import os
        from unittest.mock import patch
        from test_release import release
        import config_review
        import config_release
        for name in release.ORDER:
            self.assertEqual(config_review.config_mode(name, False), 'review')
            if name not in config_review.CONFIG_TARGETS:
                with self.assertRaises(ValueError):
                    config_review.config_mode(name, True)
        for name in ('frontend', 'backend', 'cloudflared'):
            self.assertEqual(config_review.config_mode(name, True), 'sync')
        for name in ('mlflow', 'cart-worker', 'conversion-request-worker'):
            with self.assertRaisesRegex(ValueError, 'handover'):
                config_review.config_mode(name, True)
        policy = config_review.deployment_policy
        self.enterContext(patch.object(policy, 'CUTOVER_APPS', policy.CUTOVER_APPS | {'mlflow'}))
        with patch.dict(os.environ, CD_RECOVERY_PAIRS='{}'):
            with self.assertRaises(RuntimeError):
                config_release.require_recovery(['mlflow'], 'new', 'old')
            os.environ['CD_RECOVERY_PAIRS'] = json.dumps({'mlflow': ['new', 'old']})
            config_release.require_recovery(['mlflow'], 'new', 'old')
            with self.assertRaises(RuntimeError):
                config_release.require_recovery(['mlflow'], 'other', 'old')

    def test_unreviewed_gitops_candidate_never_uses_deploy_branch(self):
        from test_release import release
        import gitops
        with self.assertRaisesRegex(ValueError, 'GitOps main'):
            gitops.preview({'gitops_revision': 'a'*40}, 'a'*40)

    def test_mlflow_must_match_rendered_revision(self):
        from unittest.mock import patch
        from test_release import release
        import rollout
        container = dict(name='mlflow', image='example@sha256:' + 'a'*64)
        obj = dict(metadata=dict(generation=1),
                   spec=dict(replicas=1, template=dict(spec=dict(containers=[container]))),
                   status=dict(observedGeneration=1, updatedReplicas=1, availableReplicas=1, readyReplicas=1))
        with patch.object(rollout, 'get', return_value=obj), self.assertRaisesRegex(RuntimeError, 'rendered image'):
            rollout.inspect_deploy('mlflow', 'mlflow', None, desired={'mlflow': 'other'})
