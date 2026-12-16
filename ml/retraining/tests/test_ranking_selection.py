"""Verify the evaluated mode follows the candidate through immutable bundle packaging."""

from copy import deepcopy
from hashlib import sha256
import json
import unittest

from ml.retraining.ranking_selection import (
    COMPARISON_FILE, SELECTION_FILE, encode, selection_artifacts, validate_selection_artifacts,
)
from ml.retraining.steps import load_targets, recommendation_decision
from ml.retraining.tests.test_steps import recommendation_report


class RankingSelectionTests(unittest.TestCase):
    def setUp(self):
        self.context = {"run_id": "selection-run", "candidate_version": "rec-2026.12.11-1",
                        "current_version": "rec-2026.12.03-1", "targets": load_targets()}
        self.report = {**recommendation_report(), **{key: self.context[key]
                        for key in ("run_id", "candidate_version", "current_version")}}
        self.model = b"fixed candidate model bytes"
        self.policy = encode({"ranking_mode": "cart_recent_purchase_popularity",
                              "demo_ranking_mode": "protected_interest_then_lightgbm"})
        self.retriever = "cf-selection-fixture"

    def files(self, report=None, context=None):
        parts = selection_artifacts(context or self.context, report or self.report,
                                    self.model, self.policy, self.retriever)
        return {"ranker.txt": self.model, "policy.json": self.policy, **parts}

    def test_hybrid_decision_and_exact_model_relation_are_packaged_together(self):
        files = self.files()
        self.assertEqual(files, self.files())
        selected = validate_selection_artifacts(files, self.retriever)
        self.assertEqual(selected["decision"], "recommend_hybrid")
        self.assertEqual(selected["mode"], "hybrid")
        self.assertEqual(selected["rec_model_version"], self.context["candidate_version"])
        self.assertEqual(selected["model_sha256"], sha256(self.model).hexdigest())
        self.assertEqual(selected["comparison_sha256"], sha256(files[COMPARISON_FILE]).hexdigest())
        self.assertEqual(json.loads(files[COMPARISON_FILE])["comparison"], self.report)

    def test_failed_mode_criteria_keep_rules_and_cannot_pass_the_existing_promotion_gate(self):
        report = deepcopy(self.report)
        report["ranking"]["ndcg"]["comparison"].update(mean_delta=-.02, ci95=[-.03, -.01])
        files = self.files(report)
        self.assertEqual(validate_selection_artifacts(files, self.retriever)["mode"], "rules")
        # Never evaluate a hybrid then publish rules under an assumed hybrid pass.
        self.assertEqual(recommendation_decision(report, self.context["targets"]), "keep")

    def test_frozen_thresholds_determine_the_selection(self):
        context = deepcopy(self.context)
        context["targets"]["T-RET-02"]["rec_purchase_requests"] = 111
        selected = validate_selection_artifacts(self.files(context=context), self.retriever)
        self.assertEqual(selected["decision"], "keep_rules")

    def test_wrong_run_or_candidate_cannot_reuse_another_evaluation(self):
        for key in ("run_id", "candidate_version", "current_version"):
            report = {**self.report, key: "different"}
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "another run or candidate"):
                self.files(report)

    def test_mixed_model_policy_or_relation_is_rejected(self):
        files = self.files()
        for key in ("ranker.txt", "policy.json"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_selection_artifacts({**files, key: files[key] + b" "}, self.retriever)
        with self.assertRaisesRegex(ValueError, "relation differs"):
            validate_selection_artifacts(files, "another-relation")

    def test_changed_selection_or_comparison_cannot_hide_behind_valid_json(self):
        files = self.files()
        selection = json.loads(files[SELECTION_FILE])
        selection["decision"] = "keep_rules"
        with self.assertRaisesRegex(ValueError, "evaluated decision"):
            validate_selection_artifacts({**files, SELECTION_FILE: encode(selection)}, self.retriever)
        proof = json.loads(files[COMPARISON_FILE])
        proof["comparison"]["run_id"] = "other-run"
        with self.assertRaisesRegex(ValueError, "evaluated decision"):
            validate_selection_artifacts({**files, COMPARISON_FILE: encode(proof)}, self.retriever)

    def test_missing_proof_or_different_metric_populations_are_rejected(self):
        files = self.files()
        for key in (COMPARISON_FILE, SELECTION_FILE):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "Incomplete"):
                validate_selection_artifacts({name: data for name, data in files.items() if name != key}, self.retriever)
        report = deepcopy(self.report)
        report["ranking"]["recall"]["requests"] += 1
        with self.assertRaisesRegex(ValueError, "different files or populations"):
            self.files(report)

    def test_nonfinite_or_reversed_confidence_intervals_are_rejected(self):
        for interval in ([.2, .1], [float("nan"), .1], [None, .1]):
            report = deepcopy(self.report)
            report["ranking"]["ndcg"]["comparison"]["ci95"] = interval
            with self.subTest(interval=interval), self.assertRaises(ValueError):
                self.files(report)


if __name__ == "__main__":
    unittest.main()
