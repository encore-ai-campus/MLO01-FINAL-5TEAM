import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ml.retraining.steps import (
    conversion_run_decision, load_targets, population_digest, recommendation_decision, recommendation_window,
    run_inputs, utc, validate_training_input,
)


def request(model):
    return {
        "model": model, "mode": "demo", "run_id": "local-176", "snapshot_id": "fixture",
        "sample_version": "synthetic", "current_version": "synthetic-before", "code_version": "a" * 40,
        "cutoff_utc": "2019-11-15T00:00:00Z", "previous_cutoff_utc": "2019-11-14T18:00:00Z",
        "delta_versions": {"gold_session_feature": 12, "silver_behavior": 15},
    }


def quality():
    return {"run_id": "local-176", "snapshot_id": "fixture", "status": "pass", "downstream_allowed": True,
            "evaluated_checks": 7, "passed_checks": 7, "failed_checks": 0,
            "delta_versions": {"gold_session_feature": 12, "silver_behavior": 15}}


def selection(context):
    return {"snapshot_id": "fixture", "delta_versions": context["delta_versions"], "sample_bps": 200,
            "sample_version": "synthetic", "last_training_event_utc": "2019-11-13T23:52:21Z",
            "last_label_confirmed_at_utc": "2019-11-14T23:59:59Z"}


def recommendation_report():
    report = {"evaluation_period_utc": ["2019-11-15T00:00:00Z", "2019-11-15T06:00:00Z"]}
    for arm, metrics in (("relation", ("candidate_recall", "recall", "ndcg")),
                         ("ranking", ("recall", "ndcg")), ("bundle", ("candidate_recall", "recall", "ndcg"))):
        report[arm] = {"population_sha256": "c" * 64}
        for metric in metrics:
            report[arm][metric] = {
                "metric": metric, "input_format": "ranked", "bootstrap": {"unit": "user"},
                "baseline_sha256": ("b" if arm == "ranking" else "a") * 64,
                "candidate_sha256": ("b" if arm == "relation" else "d") * 64,
                "requests": 120, "requests_with_truth": 110,
                "comparison": {"unit": "user", "users": 103, "mean_delta": .02, "ci95": [.005, .035]},
            }
    return report


def purchase_report():
    group = {"rows": 220, "purchase_visits": 110, "nonpurchase_visits": 110, "models": {
        "current": {"average_precision": .2, "brier_score": .1},
        "candidate": {"average_precision": .22, "brier_score": .099}}}
    period = ["2019-11-19T00:00:00Z", "2019-11-22T00:00:00Z"]
    return {"weighting": "equal_per_visit", "period_utc": period, "evaluation": {"all": group}, "decision": {
        "status": "eligible_for_team_validation", "thresholds": load_targets()["T-RET-04"],
        "evaluation_period_utc": period, "evaluation_days_with_data": 3,
        "model_versions": {"current": "old", "candidate": "new"},
        "candidate_minus_current_intervals": {"average_precision_delta_ci95": [.005, .035],
                                              "users": 220, "samples": 500}}}


class RetrainingTests(unittest.TestCase):
    def setUp(self):
        self.policy = load_targets()
        self.request = request("conversion_model")
        self.request["evaluation_period_utc"] = ["2019-11-19T00:00:00Z", "2019-11-22T00:00:00Z"]
        self.valid = run_inputs(self.request, quality(), self.policy)

    def test_recommendation_gate_freezes_image_commit_and_rejects_mismatch(self):
        import os
        from unittest.mock import patch
        spec = request("rec_model")
        del spec["code_version"]
        with patch.dict(os.environ, {"ML_TRAINING_GIT_COMMIT": "f" * 40}):
            context = run_inputs(spec, quality(), load_targets())
            self.assertEqual(context["code_version"], "f" * 40)
            self.assertNotIn("code_version", spec)
            with self.assertRaisesRegex(ValueError, "differs"):
                run_inputs({**spec, "code_version": "a" * 40}, quality(), load_targets())

    def test_gate_closes_for_failed_or_incomplete_attempt(self):
        for change in [{"status": s} for s in ("missing_check", "violation", "execution_error", "count_mismatch")] + [
            {"run_id": "other"}, {"snapshot_id": "stale"}, {"passed_checks": 6}, {"downstream_allowed": False},
            {"failed_checks": 1}, {"evaluated_checks": 0, "passed_checks": 0},
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                run_inputs(self.request, {**quality(), **change}, self.policy)

    def test_cutoff_and_interval(self):
        for change in [{"mode": "normal"}, {"previous_cutoff_utc": self.request["cutoff_utc"]},
                       {"delta_versions": {"t": True}}, {"cutoff_utc": "2019-11-15"}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                run_inputs({**self.request, **change}, quality(), self.policy)
        self.assertEqual(self.valid["cutoff_utc"], self.request["cutoff_utc"])

    def test_invalid_run_id_stops_both_models_before_input_preparation(self):
        from ml.retraining.airflow_tasks import add_model_tasks

        sdk = SimpleNamespace(task=lambda fn=None, **kw: fn if fn else (lambda f: f),
                              task_group=lambda **kw: lambda f: f,
                              get_current_context=lambda: {"dag": SimpleNamespace(max_active_runs=1)})
        for model in ("rec_model", "conversion_model"):
            for invalid in (None, 12, "", " ", "run/1", "run\\1", "run.1", "run:1", "실행1", "a\n"):
                spec = {**self.request, "model": model, "run_id": invalid}
                worker = Mock()
                with self.subTest(model=model, run_id=invalid), patch.dict(sys.modules, {"airflow.sdk": sdk}):
                    with self.assertRaisesRegex(ValueError, "run_id"):
                        add_model_tasks(model, spec, {**quality(), "run_id": invalid}, self.policy, worker)
                    self.assertEqual(worker.mock_calls, [])

    def test_agreed_run_ids_are_preserved_for_both_models(self):
        for model in ("rec_model", "conversion_model"):
            for value in ("A", "0", "replay_20191115-001"):
                spec = {**self.request, "model": model, "run_id": value}
                with self.subTest(model=model, run_id=value):
                    result = run_inputs(spec, {**quality(), "run_id": value}, self.policy)
                    self.assertEqual(result["run_id"], value)

    def test_matching_audit_versions_allow_zero_and_ignore_table_order_for_both_models(self):
        for model in ("rec_model", "conversion_model"):
            spec = {**request(model), "delta_versions": {"gold_session_feature": 0, "silver_behavior": 1}}
            audit = {**quality(), "delta_versions": {"silver_behavior": 1, "gold_session_feature": 0}}
            original_spec, original_audit = deepcopy(spec), deepcopy(audit)
            with self.subTest(model=model):
                context = run_inputs(spec, audit, self.policy)
                self.assertEqual(context["delta_versions"], {"gold_session_feature": 0, "silver_behavior": 1})
                self.assertEqual(spec, original_spec)
                self.assertEqual(audit, original_audit)
                self.assertIsNot(spec["delta_versions"], audit["delta_versions"])

    def test_published_audit_must_carry_inspected_table_versions_before_either_worker_runs(self):
        from mlops import quality_publication

        # The stored audit row has its own run, snapshot and attempt. Versions
        # read from the training request cannot substitute for audit evidence.
        row = {"case": "clean", "attempt": 1, "status": "pass", "evaluated_checks": 10,
               "passed_checks": 10, "failed_checks": 0, "elapsed_seconds": 0.5,
               "peak_process_tree_rss_bytes": 1024, "alert_requested": False,
               "downstream_allowed": True, "error_summary": "", "run_id": "local-176",
               "snapshot_id": "fixture"}
        for model in ("rec_model", "conversion_model"):
            spec = {**request(model), "audit_attempt": 1, "delta_versions": {"silver_behavior": 0}}
            for extra, error in (
                ({}, "Quality audit must provide delta_versions"),
                ({"delta_version": 0}, "Quality audit must provide delta_versions"),
                ({"delta_versions": {"silver_behavior": 1}}, "Delta tables or versions differ"),
                ({"delta_versions": {"silver_behavior": 0, "gold_session_feature": 3}}, "Delta tables or versions differ"),
                ({"delta_versions": {"silver_behavior": 0}}, None),
            ):
                stored = {**row, **extra}
                with self.subTest(model=model, audit=extra), patch.object(
                    quality_publication, "object_bytes", return_value=(json.dumps(stored).encode(), "etag")
                ) as read:
                    if error is None:
                        audit = quality_publication.load_audit(Mock(), "bucket", spec)
                        self.assertEqual(audit, stored)
                        self.assertEqual(run_inputs(spec, audit, self.policy)["delta_versions"], spec["delta_versions"])
                    else:
                        with self.assertRaisesRegex(ValueError, error):
                            run_inputs(spec, stored, self.policy)
                        # Either the shared reader or the ML gate may reject the published row.
                        with self.assertRaisesRegex(ValueError, "(?i)delta"):
                            audit = quality_publication.load_audit(Mock(), "bucket", spec)
                            run_inputs(spec, audit, self.policy)
                    self.assertEqual(read.call_args.args[2], "quality/local-176/fixture/1.json")

    def test_missing_malformed_or_different_audit_versions_stop_both_models_before_preparation(self):
        from ml.retraining.airflow_tasks import add_model_tasks

        sdk = SimpleNamespace(task=lambda fn=None, **kw: fn if fn else (lambda f: f),
                              task_group=lambda **kw: lambda f: f,
                              get_current_context=lambda: {"dag": SimpleNamespace(max_active_runs=1)})
        missing = quality()
        del missing["delta_versions"]
        invalid = [missing] + [{**quality(), "delta_versions": value} for value in (
            None, {}, [], "silver_behavior@15", 15,
            {"gold_session_feature": False, "silver_behavior": 1},
            {"gold_session_feature": 0, "silver_behavior": True},
            {"gold_session_feature": 0, "silver_behavior": 1.0},
            {"gold_session_feature": 0, "silver_behavior": "1"},
            {"gold_session_feature": 0, "silver_behavior": -1},
            {"": 0}, {" ": 0}, {1: 0},
            {"silver_behavior": 1},
            {"gold_session_feature": 0, "silver_behavior": 1, "feedback_raw": 0},
            {"gold_session_feature": 0, "behavior_raw": 1},
            {"gold_session_feature": 0, "silver_behavior": 2},
        )]
        for model in ("rec_model", "conversion_model"):
            spec = {**self.request, "model": model, "delta_versions": {"gold_session_feature": 0, "silver_behavior": 1}}
            for audit in invalid:
                worker = Mock()
                original_spec, original_audit = deepcopy(spec), deepcopy(audit)
                with self.subTest(model=model, audit=audit), patch.dict(sys.modules, {"airflow.sdk": sdk}):
                    with self.assertRaisesRegex(ValueError, "Delta"):
                        add_model_tasks(model, spec, audit, self.policy, worker)
                    self.assertEqual(worker.mock_calls, [])
                    self.assertEqual(spec, original_spec)
                    self.assertEqual(audit, original_audit)

    def test_sample_and_strict_training_cutoffs(self):
        selected = selection(self.valid)
        self.assertEqual(validate_training_input(self.valid, selected), selected)
        for change in [{"last_training_event_utc": self.request["cutoff_utc"]},
                       {"last_label_confirmed_at_utc": self.request["cutoff_utc"]}, {"sample_bps": 1000},
                       {"delta_versions": {"t": 2}}, {"sample_version": ""}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_training_input(self.valid, {**selected, **change})

    def test_only_integer_versions_identify_the_selected_delta_snapshot(self):
        for model in ("rec_model", "conversion_model"):
            spec = {**request(model), "delta_versions": {"gold_session_feature": 0, "silver_behavior": 1}}
            audit = {**quality(), "delta_versions": {"gold_session_feature": 0, "silver_behavior": 1}}
            context = run_inputs(spec, audit, self.policy)
            selected = selection(context)
            self.assertEqual(validate_training_input(context, selected), selected)
            for invalid in ({"gold_session_feature": False, "silver_behavior": 1},
                            {"gold_session_feature": 0, "silver_behavior": 1.0}, {1: 0}):
                with self.subTest(model=model, invalid=invalid):
                    with self.assertRaises(ValueError):
                        run_inputs({**spec, "delta_versions": invalid}, audit, self.policy)
                    with self.assertRaises(ValueError):
                        validate_training_input(context, {**selected, "delta_versions": invalid})

    def test_recommendation_independent_gates(self):
        report = recommendation_report()
        self.policy["T-RET-08"].update(minimum_ndcg_gain=None, maximum_auxiliary_drop=None)
        self.assertEqual(recommendation_decision(report, self.policy), "defer")
        self.policy["T-RET-08"].update(minimum_ndcg_gain=.01, maximum_auxiliary_drop=.01)
        self.assertEqual(recommendation_decision(report, self.policy), "candidate")
        for arm, metric, value in (("relation", "candidate_recall", -.001), ("ranking", "recall", -.011),
                                   ("bundle", "ndcg", .001)):
            changed = recommendation_report()
            changed[arm][metric]["comparison"]["mean_delta"] = value
            self.assertEqual(recommendation_decision(changed, self.policy), "keep")
        report["bundle"]["ndcg"]["comparison"]["ci95"] = [0, .01]
        self.assertEqual(recommendation_decision(report, self.policy), "keep")

    def test_confirmed_bundle_thresholds_allow_zero_auxiliary_drop(self):
        self.assertEqual(self.policy["T-RET-08"], {
            "ndcg_ci_floor_exclusive": 0, "minimum_ndcg_gain": 0, "maximum_auxiliary_drop": 0})
        report = recommendation_report()
        for metric in ("recall", "candidate_recall"):
            report["bundle"][metric]["comparison"]["mean_delta"] = 0
        self.assertEqual(recommendation_decision(report, self.policy), "candidate")
        for metric in ("recall", "candidate_recall", "ndcg"):
            changed = deepcopy(report)
            changed["bundle"][metric]["comparison"]["mean_delta"] = -0.000001
            with self.subTest(metric=metric):
                self.assertEqual(recommendation_decision(changed, self.policy), "keep")

    def test_confirmed_zero_gain_preserves_strict_confidence_and_count_gates(self):
        for arm in ("ranking", "bundle"):
            for lower in (0, -0.000001):
                report = recommendation_report()
                report[arm]["ndcg"]["comparison"]["ci95"][0] = lower
                with self.subTest(arm=arm, lower=lower):
                    self.assertEqual(recommendation_decision(report, self.policy), "keep")
        report = recommendation_report()
        for arm in ("relation", "ranking", "bundle"):
            for score in report[arm].values():
                if isinstance(score, dict):
                    score["requests_with_truth"] = 99
                    score["comparison"]["users"] = 99
        self.assertEqual(recommendation_decision(report, self.policy), "defer")

    def test_missing_confirmed_value_in_an_external_policy_still_defers(self):
        for key in ("minimum_ndcg_gain", "maximum_auxiliary_drop"):
            policy = deepcopy(self.policy)
            policy["T-RET-08"][key] = None
            with self.subTest(key=key):
                self.assertEqual(recommendation_decision(recommendation_report(), policy), "defer")

    def test_recommendation_demo_window_uses_one_configured_cycle(self):
        context = run_inputs(request("rec_model"), quality(), self.policy)
        start = context["cutoff_utc"]
        period = recommendation_report()["evaluation_period_utc"]
        recommendation_window(context, period)
        for end in ("2019-11-15T00:30:00Z", "2019-11-15T12:00:00Z"):
            with self.subTest(end=end), self.assertRaisesRegex(ValueError, "one demo replay cycle"):
                recommendation_window(context, (start, end))
        context["targets"]["T-RET-07"]["demo_replay_hours"] = 3
        recommendation_window(context, [start, "2019-11-15T03:00:00Z"])
        with self.assertRaisesRegex(ValueError, "overlaps"):
            recommendation_window(context, ["2019-11-14T23:59:59Z", "2019-11-15T02:59:59Z"])

    def test_rec_requires_same_population_and_evidence(self):
        small = recommendation_report()
        small["relation"]["recall"].update(requests=50, requests_with_truth=40)
        small["relation"]["recall"]["comparison"]["users"] = 39
        with self.assertRaisesRegex(ValueError, "populations"):
            recommendation_decision(small, self.policy)
        report = recommendation_report()
        report["ranking"]["ndcg"]["candidate_sha256"] = "c" * 64
        with self.assertRaises(ValueError):
            recommendation_decision(report, self.policy)
        report["relation"]["population_sha256"] = "e" * 64
        with self.assertRaisesRegex(ValueError, "populations"):
            recommendation_decision(report, self.policy)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "ranked.jsonl"
            row = {"request_id": "r", "user": "u", "eligible_purchase_ids": [3, 5]}
            path.write_text(json.dumps(row), encoding="utf-8")
            before = population_digest(path)
            path.write_text(json.dumps({**row, "eligible_purchase_ids": [5, 3], "ranked_ids": []}), encoding="utf-8")
            self.assertEqual(population_digest(path), before)
            path.write_text(json.dumps({**row, "user": "other"}), encoding="utf-8")
            self.assertNotEqual(population_digest(path), before)

    def test_mixed_candidate_files_fail_before_registration_even_with_few_requests(self):
        for arm, field in (("relation", "candidate_sha256"), ("ranking", "baseline_sha256"),
                           ("ranking", "candidate_sha256"), ("bundle", "candidate_sha256")):
            for low_count in (False, True):
                report = recommendation_report()
                for value in report[arm].values():
                    if isinstance(value, dict):
                        value[field] = "e" * 64
                if low_count:
                    for group in (report[a] for a in ("relation", "ranking", "bundle")):
                        for value in group.values():
                            if isinstance(value, dict):
                                value.update(requests=0, requests_with_truth=0)
                                value["comparison"] = {"unit": "user", "users": 0,
                                                       "mean_delta": None, "ci95": [None, None]}
                with self.subTest(arm=arm, field=field, low_count=low_count), self.assertRaisesRegex(
                        ValueError, "different candidate files"):
                    recommendation_decision(report, self.policy)

    def test_reserved_december_in_any_development_window_is_rejected(self):
        from ml.retraining.steps import conversion_window, development_window
        before, boundary, after = "2019-11-30T18:00:00Z", "2019-12-01T00:00:00Z", "2019-12-01T06:00:00Z"
        development_window(*map(utc, (before, boundary)))
        for model in ("rec_model", "conversion_model"):
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, "reserved December"):
                run_inputs({**request(model), "cutoff_utc": after}, quality(), self.policy)
            with self.assertRaisesRegex(ValueError, "reserved December"):
                validate_training_input({**request(model), "cutoff_utc": after}, selection(request(model)))
        for period in ((before, after), (boundary, after)):
            with self.assertRaisesRegex(ValueError, "reserved December"):
                recommendation_window(request("rec_model"), period)
            with self.assertRaisesRegex(ValueError, "reserved December"):
                conversion_window(self.request["cutoff_utc"], period)
        recommendation_window(request("rec_model"), (before, boundary))
        conversion_window(self.request["cutoff_utc"], (before, boundary))

    def test_configured_purchase_minimum_and_endpoint_roundoff(self):
        from ml.conversion_model.evaluation.candidate_decision import decision_record
        report = purchase_report()
        group = report["evaluation"]["all"]
        group.update(rows=100, purchase_visits=50, nonpurchase_visits=50)
        self.policy["T-RET-02"]["conversion_sessions_per_label"] = 50
        args = dict(current_key="current", candidate_key="candidate", model_versions={"current": "old", "candidate": "new"},
                    evaluation_period_utc=report["period_utc"], thresholds=self.policy["T-RET-04"],
                    minimum_visits_per_label=50)
        report["decision"] = {**decision_record(group, report["decision"]["candidate_minus_current_intervals"], **args),
                              "evaluation_days_with_data": 3}
        self.assertEqual(self.purchase_decision(report), "candidate")
        group["models"]["candidate"]["average_precision"] = 1.000000000000002
        record = decision_record(group, report["decision"]["candidate_minus_current_intervals"], **args)
        self.assertEqual(record["status"], "eligible_for_team_validation")
        self.assertEqual(record["scores"]["average_precision"]["candidate"], 1.)
        self.assertEqual(group["models"]["candidate"]["average_precision"], 1.000000000000002)
        for invalid in (1.001, float("nan"), float("inf"), -0.001):
            group["models"]["candidate"]["average_precision"] = invalid
            self.assertEqual(decision_record(group, report["decision"]["candidate_minus_current_intervals"],
                                            **args)["status"], "insufficient_data")

    def purchase_decision(self, report):
        return conversion_run_decision(
            report, self.policy, cutoff_utc=self.request["cutoff_utc"],
            evaluation_period=self.request["evaluation_period_utc"],
            model_versions={"current": "old", "candidate": "new"},
        )

    def test_purchase_rejects_unrelated_models_and_periods_before_decision(self):
        for key in ("current", "candidate"):
            report = purchase_report()
            report["decision"]["model_versions"][key] = "other"
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "different model versions"):
                self.purchase_decision(report)
        report = purchase_report()
        for period in (["2019-10-01T00:00:00Z", "2019-10-04T00:00:00Z"],
                       ["2019-11-20T00:00:00Z", "2019-11-23T00:00:00Z"]):
            report["period_utc"] = report["decision"]["evaluation_period_utc"] = period
            with self.subTest(period=period), self.assertRaisesRegex(ValueError, "pinned evaluation period"):
                self.purchase_decision(report)
        self.request["evaluation_period_utc"] = ["2019-10-01T00:00:00Z", "2019-10-04T00:00:00Z"]
        with self.assertRaisesRegex(ValueError, "overlaps training"):
            self.purchase_decision(report)

    def test_purchase_respects_existing_decision(self):
        report = purchase_report()
        self.assertEqual(self.purchase_decision(report), "candidate")
        report["evaluation"]["all"]["models"]["candidate"]["brier_score"] = .11
        report["decision"]["status"] = "keep_current_metrics"
        self.assertEqual(self.purchase_decision(report), "keep")
        report["evaluation"]["all"]["purchase_visits"] = 99
        self.assertEqual(self.purchase_decision(report), "defer")
        report["evaluation"]["all"]["purchase_visits"] = 110
        report["decision"]["evaluation_days_with_data"] = 2
        self.assertEqual(self.purchase_decision(report), "defer")

    def test_purchase_task_path_checks_evidence_before_registration(self):
        from ml.retraining.airflow_tasks import add_model_tasks

        sdk = SimpleNamespace(task=lambda fn=None, **kw: fn if fn is not None else (lambda decorated: decorated), task_group=lambda **kwargs: lambda fn: fn,
                              get_current_context=lambda: {"dag": SimpleNamespace(max_active_runs=1)})
        for fault in ("period", "current", "candidate", None):
            worker = Mock()
            worker.training_input.return_value = selection(self.request)
            worker.train.return_value = "v2"
            worker.serving_validation_passed.return_value = False
            report = purchase_report()
            report.update(run_id=self.request["run_id"], current_version=self.request["current_version"],
                          candidate_version="v2")
            report["decision"]["model_versions"] = {"current": report["current_version"], "candidate": "v2"}
            if fault == "period":
                report["period_utc"] = report["decision"]["evaluation_period_utc"] = [
                    "2019-11-01T00:00:00Z", "2019-11-04T00:00:00Z"]
            elif fault:
                report["decision"]["model_versions"][fault] = "unrelated"
            worker.compare.return_value = report
            with self.subTest(fault=fault), patch.dict(sys.modules, {"airflow.sdk": sdk}), \
                    patch("ml.retraining.airflow_tasks.claim_training_cutoff"):
                args = ("conversion_model", self.request, quality(), self.policy, worker)
                if fault:
                    with self.assertRaisesRegex(ValueError, "evaluation period|model versions"):
                        add_model_tasks(*args)
                    worker.register_candidate.assert_not_called()
                else:
                    self.assertEqual(add_model_tasks(*args), "defer")
                    worker.register_candidate.assert_called_once()
                worker.switch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
