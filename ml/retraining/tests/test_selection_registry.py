"""Read new recommendation bundles through the real registry S3 boundary."""

from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from ml import trial_registry as registry
from ml.retraining.ranking_selection import selection_artifacts, SELECTION_FILE, COMPARISON_FILE, encode
from ml.retraining.steps import load_targets
from ml.retraining.tests.test_steps import recommendation_report


class SelectionRegistryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.context = {"run_id": "selection-registry", "current_version": "rec-2026.12.03-1",
                        "candidate_version": "rec-2026.12.11-1", "targets": load_targets()}
        self.comparison = {**recommendation_report(), **{key: self.context[key]
                           for key in ("run_id", "candidate_version", "current_version")}}
        self.policy = encode({"ranking_mode": "cart_recent_purchase_popularity",
                              "demo_ranking_mode": "protected_interest_then_lightgbm"})
        self.model = b"ranker-boundary-fixture"
        self.relation = {"retriever_version": "cf-registry"}
        self.report = {"features": ["fixture"], "price_policy": "fixture-policy", "input_code_version": "feature-v1",
                       "training_input": {"team_sample": {"version": "sample-v1"}},
                       "checksums": {"ranker.txt": sha256(self.model).hexdigest(),
                                     "policy.json": sha256(self.policy).hexdigest()}}
        self.receipt = {"feature_version": "feature-v1", "sample_version": "sample-v1",
                        "deploy_version": self.context["candidate_version"]}
        self.sentinel = object()
        self.enterContext(patch.object(registry, "recommendation_contract", return_value=(["fixture"], "fixture-policy")))
        self.enterContext(patch.object(registry, "read_ranker", return_value=self.sentinel))
        self.files = {"ranker.txt": self.model, "policy.json": self.policy,
                      **selection_artifacts(self.context, self.comparison, self.model, self.policy,
                                            self.relation["retriever_version"])}
        for name, data in self.files.items():
            (self.folder/name).write_bytes(data)

    def packaged(self):
        return registry.recommendation_files(self.folder, self.receipt, self.relation, encode(self.report))

    def read(self, files, settings, version=None):
        manifest = encode({"checksums": {name: sha256(data).hexdigest() for name, data in files.items()},
                           "settings": settings, "relation": self.relation})
        objects = {**{f"bundle/{name}": data for name, data in files.items()}, "bundle/manifest.json": manifest}
        s3 = Mock()
        s3.get_object.side_effect = lambda **kw: {"Body": io.BytesIO(objects[kw["Key"]]), "ETag": "fixture-etag"}
        pointer = {"mlflow_model": "rec_recommendation", "rec_model_version": version or self.context["candidate_version"],
                   "bundle_key": "bundle/manifest.json", "bundle_sha256": sha256(manifest).hexdigest(), "settings": settings}
        return registry.read_trial(s3, "fixture-bucket", pointer, lambda relation: relation == self.relation)

    def test_selection_and_comparison_survive_packaging_and_s3_reload(self):
        files, settings = self.packaged()
        self.assertEqual({SELECTION_FILE, COMPARISON_FILE} & files.keys(), {SELECTION_FILE, COMPARISON_FILE})
        self.assertIs(self.read(files, settings), self.sentinel)

    def test_legacy_bundle_can_still_be_read_without_rewriting_it(self):
        files, settings = self.packaged()
        legacy = {name: data for name, data in files.items() if name not in (SELECTION_FILE, COMPARISON_FILE)}
        self.assertIs(self.read(legacy, settings), self.sentinel)

    def test_incomplete_selection_pair_cannot_be_packaged_or_read(self):
        files, settings = self.packaged()
        (self.folder/COMPARISON_FILE).unlink()
        with self.assertRaisesRegex(ValueError, "Incomplete bundled"):
            self.packaged()
        with self.assertRaisesRegex(ValueError, "Incomplete recommendation manifest"):
            self.read({name: data for name, data in files.items() if name != COMPARISON_FILE}, settings)

    def test_selection_from_another_deployment_is_rejected(self):
        files, settings = self.packaged()
        with self.assertRaisesRegex(ValueError, "another deployment"):
            self.read(files, settings, version="rec-2026.12.11-2")
        self.receipt["deploy_version"] = "rec-2026.12.11-2"
        with self.assertRaisesRegex(ValueError, "another deployment"):
            self.packaged()

    def test_fresh_manifest_checksum_cannot_hide_a_changed_ranking_choice(self):
        files, settings = self.packaged()
        selected = json.loads(files[SELECTION_FILE])
        selected["decision"] = "keep_rules"
        with self.assertRaisesRegex(ValueError, "evaluated decision"):
            self.read({**files, SELECTION_FILE: encode(selected)}, settings)


if __name__ == "__main__":
    unittest.main()
