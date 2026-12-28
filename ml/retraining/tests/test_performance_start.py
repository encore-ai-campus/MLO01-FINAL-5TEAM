"""Local synthetic performance signals. Stop at the worker boundary without a fit or DAG submission."""

import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from ml.conversion_model.storage import read_json, write_json
from ml.conversion_model.tests.test_october_training import fixture
from ml.rec_model.serving_selection import RULES
from ml.retraining import performance_start
from ml.retraining.model_inputs import model_run_inputs
from ml.retraining.performance_decline import review_performance
from ml.retraining.performance_start import TRIGGER, performance_gate, prepare_decline_request
from ml.retraining.steps import load_targets
from ml.retraining.tests import test_cutoff_inputs as pair


def november_snapshot(folder):
    """Preserve the October train/validation rows and move the synthetic held-out visit."""
    sample = fixture(folder)
    for name in ("observations", "visits", "truth"):
        path = folder / f"{name}.jsonl"
        rows = path.read_text(encoding="utf-8").replace("2019-10-27T", "2019-11-27T")
        path.write_text(rows, encoding="utf-8", newline="\n")
    metadata = folder / "snapshot.json"
    write_json(metadata, {**read_json(metadata), "complete_before_utc": "2019-11-30T00:00:00Z"})
    return sample


class PerformanceStartTests(TestCase):
    def setUp(self):
        case = self.case = pair.CutoffInputsTests()
        with patch.object(pair.test_conversion_worker, "fixture", november_snapshot):
            case.setUp()
        self.addCleanup(case.doCleanups)
        self.request, self.sources, self.objects = case.request(raw=True, month=11)
        # Test-only policy. No change to targets.json.
        self.targets = {**case.targets, "T-DRIFT-01": {
            "baseline_ndcg": .5, "drop_fraction": .1, "period_seconds": 86400,
            "minimum_requests": 1000, "consecutive": 2}}
        self.mode = {"ranking_mode": RULES, "rec_model_version": case.source["current_version"],
                     "retriever_version": self.sources["rec_model"]["current_bundle"]["retriever_version"]}
        self.windows = []
        for day in (25, 26):
            end = f"2019-11-{day + 1}T00:00:00Z"
            self.windows.append(dict(**self.mode, replay_run_id=case.source["replay_run_id"],
                start_utc=f"2019-11-{day}T00:00:00Z", end_utc=end, available_at_utc=end,
                valid_purchase_requests=1000, normal_requests=1000, excluded=0, pending=0,
                without_purchase=0, boundary=0, ndcg_at_10=.44))
        self.path = case.root / "performance.json"
        self.request["trigger"] = TRIGGER
        self.save()

    def save(self):
        write_json(self.path, {"replay_run_id": self.case.source["replay_run_id"],
                   "period_utc": [self.windows[0]["start_utc"], self.windows[-1]["end_utc"]],
                   "recommendation": {"windows": self.windows}})
        self.request["performance_input"] = {**self.mode, "report": pair.ref(self.path)}

    def prepare(self, targets=None):
        return prepare_decline_request(self.request, self.sources, self.objects, "fixture",
                                       targets=self.targets if targets is None else targets)

    def save_shared_windows(self, first, second, last_count=500):
        for row, day, score, count in zip(self.windows, (21, 24), (first, second), (500, last_count)):
            end = f"2019-11-{day + 3}T00:00:00Z"
            row.update(start_utc=f"2019-11-{day}T00:00:00Z", end_utc=end, available_at_utc=end,
                       valid_purchase_requests=count, normal_requests=count, ndcg_at_10=score)
        self.save()

    def test_submission_skips_non_triggers_and_failed_input_checks(self):
        client = Mock()
        for first, second, count, reason in (
            (.4, .4, 500, "within_range"),
            (.4, .30, 500, "await_next_window"),
            (.30, .30, 499, "insufficient_requests"),
        ):
            self.save_shared_windows(first, second, count)
            result = self.submit(client)
            self.assertEqual(result["decision"]["reason"], reason)
            self.assertIsNone(result["delivery"])
        self.save_shared_windows(.30, .30)
        with self.assertRaisesRegex(ValueError, "below T-RET-02"):
            self.submit(client)
        self.path.write_bytes(self.path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.submit(client)
        self.assertEqual(client.mock_calls, [])
        self.case.train.assert_not_called()

    def submit(self, client):
        return performance_start.submit_decline_request(
            self.request, self.sources, self.objects, "fixture", client=client
        )

    def test_submit_entire_pinned_pair_to_dedicated_dag(self):
        client = Mock()
        dag = "performance_decline_retraining"
        path = f"/api/v2/dags/{dag}/dagRuns"
        run_id = self.request["run_id"]
        with patch.object(performance_start, "load_targets", return_value=self.targets):
            client.post.side_effect = lambda url, json: Mock(
                status_code=200, **{"json.return_value": dict(json, dag_id=dag, state="queued")})
            result = self.submit(client)
            saved = read_json(self.case.output / run_id / "inputs" / "request.json")
            client.post.assert_called_once_with(path, json={
                "dag_run_id": run_id, "logical_date": None, "conf": saved})
            self.assertEqual(result["request"], saved)
            self.assertFalse(result["delivery"]["existing"])
            client.get.assert_not_called()
            client.post.side_effect = None
            client.post.return_value.status_code = 409
            client.get.return_value.status_code = 200
            client.get.return_value.json.return_value = dict(
                dag_id=dag, dag_run_id=run_id, conf=saved, state="running")
            retry = self.submit(client)
            client.get.assert_called_once_with(f"{path}/{run_id}")
            self.assertTrue(retry["delivery"]["existing"])
            self.assertEqual(retry["request"], saved)
        self.case.train.assert_not_called()

    def test_same_training_and_replay_id_cannot_submit(self):
        self.request["run_id"] = self.request["replay_run_id"]
        client = Mock()
        with self.assertRaisesRegex(ValueError, "replay"):
            self.submit(client)
        self.assertFalse(self.case.output.exists())
        self.assertEqual(client.mock_calls, [])

    def test_delivery_never_clears_or_replaces_a_conflicting_run(self):
        client = Mock()
        prepared = self.prepare()
        conf = prepared["request"]
        run = dict(dag_id="performance_decline_retraining", dag_run_id=conf["run_id"],
                   state="queued", conf=conf)
        with patch.object(performance_start, "prepare_decline_request", return_value=prepared):
            client.post.return_value.status_code = 409
            client.get.return_value.status_code = 200
            for change in ({"dag_id": "common_model_retraining"}, {"dag_run_id": "other"},
                           {"state": "failed"}, {"conf": {**conf, "mode": "other"}}, {"conf": None}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    client.get.return_value.json.return_value = {**run, **change}
                    self.submit(client)
            client.get.return_value.status_code = 404
            with self.assertRaisesRegex(RuntimeError, "404"):
                self.submit(client)
            self.assertEqual({call[0] for call in client.method_calls}, {"get", "post"})
            client.reset_mock()
            for status in (403, 503):
                client.post.return_value.status_code = status
                with self.assertRaisesRegex(RuntimeError, str(status)):
                    self.submit(client)
            client.post.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                self.submit(client)
            self.assertEqual(client.post.call_count, 3)
            client.get.assert_not_called()
        self.case.train.assert_not_called()

    def test_shared_policy_boundaries_and_training_minimum_are_independent(self):
        targets = load_targets()
        self.assertEqual(targets["T-DRIFT-01"], {
            "baseline_ndcg": .342398, "drop_fraction": .1, "period_seconds": 259200,
            "minimum_requests": 500, "consecutive": 2})
        self.save_shared_windows(.3081582, .3081582)
        decision = performance_gate(self.request, targets)
        self.assertTrue(decision["trigger"])
        self.assertEqual(decision["reason"], "sustained_drop")
        self.assertEqual(decision["ndcg_limit"], .3081582)
        # A valid performance signal cannot waive the separate training-data minimum.
        with self.assertRaisesRegex(ValueError, "below T-RET-02"):
            prepare_decline_request(self.request, self.sources, self.objects, "fixture")
        self.assertFalse((self.case.output / self.request["run_id"] / "inputs" / "request.json").exists())
        self.case.train.assert_not_called()

    def test_shared_policy_blocks_short_windows_and_insufficient_evidence(self):
        with self.assertRaisesRegex(ValueError, "align"):
            prepare_decline_request(self.request, self.sources, self.objects, "fixture")
        with patch("ml.retraining.performance_start.prepare_cutoff_request") as builder:
            for first, second, count, reason in (
                (.3081583, .3081582, 500, "await_next_window"),
                (.3081582, .3081583, 500, "within_range"),
                (.3081582, .3081582, 499, "insufficient_requests"),
            ):
                with self.subTest(reason=reason):
                    self.save_shared_windows(first, second, count)
                    result = prepare_decline_request(self.request, self.sources, self.objects, "fixture")
                    self.assertEqual(result["decision"]["reason"], reason)
                    self.assertIsNone(result["request"])
            builder.assert_not_called()

    @patch.dict(os.environ, ML_REQUIRE_CUTOFF_MANIFESTS="1")
    def test_sustained_drop_crosses_real_input_gates_and_stops_before_training(self):
        built = self.prepare()
        self.assertTrue(built["decision"]["trigger"])
        self.assertEqual(built["decision"]["reason"], "sustained_drop")
        self.assertEqual(built["decision"]["performance_sha256"], pair.ref(self.path)["sha256"])
        request = built["request"]
        self.assertEqual(request["trigger"], TRIGGER)
        audit = pair.load_quality_audit(self.objects, "fixture", request)
        for model in pair.MODELS:
            context = model_run_inputs(self.case.projected(model, request), audit, self.targets)
            selected = self.case.worker.training_input(context)
            self.assertEqual(selected["replay_run_id"], request["replay_run_id"])
            field = "spec_sha256" if model == "conversion_model" else "input_manifest_sha256"
            self.assertEqual(selected[field], request["input_manifests"][model]["sha256"])
        checks = self.case.output / request["run_id"] / "conversion_model" / "input-check.json"
        # The paired fixture adds two labeled visits so the input gate sees both classes.
        self.assertEqual(read_json(checks)["usable_rows"]["evaluation"], 3)
        receipt = read_json(Path(request["input_check"]["path"]))
        self.assertEqual(receipt["checks"]["conversion_model"]["evaluation_counts"],
                         {"purchase_visits": 2, "nonpurchase_visits": 1})
        self.assertEqual(self.prepare(), built)
        self.case.train.assert_not_called()
        self.path.write_bytes(self.path.read_bytes() + b" ")
        for model in pair.MODELS:
            with self.assertRaisesRegex(ValueError, "checksum"):
                model_run_inputs(self.case.projected(model, request), self.case.audit, self.targets)

    def test_distribution_alert_alone_does_not_release_a_request(self):
        for row in self.windows:
            row["ndcg_at_10"] = .52
        self.save()
        diagnostic = self.case.root / "distribution.json"
        write_json(diagnostic, {
            "replay_run_id": self.request["replay_run_id"],
            "period_utc": read_json(self.path)["period_utc"],
            "metrics": [{"indicator": "synthetic", "measured": .9, "threshold": .6}],
        })
        diagnosed = review_performance(
            pair.ref(self.path), scope={**self.mode, "replay_run_id": self.request["replay_run_id"]},
            cutoff_utc=self.request["cutoff_utc"], policy=self.targets["T-DRIFT-01"],
            distribution=pair.ref(diagnostic))
        self.assertEqual(diagnosed["distribution"]["sha256"], pair.ref(diagnostic)["sha256"])
        self.assertFalse(diagnosed["trigger"])
        result = self.prepare()
        self.assertEqual(result["decision"], {**diagnosed, "distribution": None})
        self.assertIsNone(result["request"])
        self.assertFalse(self.case.output.exists())
        self.case.train.assert_not_called()

    def test_one_drop_recovery_and_incomplete_windows_never_prepare_inputs(self):
        cases = [
            ({"ndcg_at_10": .51}, {}, "await_next_window"),
            ({}, {"ndcg_at_10": .51}, "within_range"),
            ({}, {"valid_purchase_requests": 999, "normal_requests": 999}, "insufficient_requests"),
            ({}, {"available_at_utc": "2019-11-27T00:00:01Z"}, "missing_latest_window"),
        ]
        original = self.windows
        for first, second, reason in cases:
            with self.subTest(reason=reason), patch("ml.retraining.performance_start.prepare_cutoff_request") as build:
                self.windows = [{**original[0], **first}, {**original[1], **second}]
                self.save()
                result = self.prepare()
                self.assertEqual(result["decision"]["reason"], reason)
                self.assertFalse(result["decision"]["trigger"])
                self.assertIsNone(result["request"])
                build.assert_not_called()
        self.assertFalse(self.case.output.exists())
        self.case.train.assert_not_called()

    def test_both_workers_require_original_performance_request_after_preparation(self):
        built = self.prepare()["request"]
        # A second report can be valid and yield the same decision without being the approved input.
        self.path = self.path.with_name("replacement.json")
        self.windows[-1]["ndcg_at_10"] = .43
        self.save()
        stripped = {k: v for k, v in built.items() if k not in ("trigger", "performance_input")}
        changes = {
            "report": {**built, "performance_input": self.request["performance_input"]},
            "scheduled": stripped,
            "previous": {**built, "previous_cutoff_utc": "2019-11-25T00:00:00Z"},
            "mode": {**built, "mode": "normal"},
        }
        for model in pair.MODELS:
            for name, request in changes.items():
                with self.subTest(model=model, change=name), self.assertRaisesRegex(ValueError, "pinned"):
                    model_run_inputs(self.case.projected(model, request), self.case.audit, self.targets)
            model_run_inputs(self.case.projected(model, built), self.case.audit, self.targets)
        self.case.train.assert_not_called()

    def test_october_decline_is_rejected_before_input_preparation(self):
        for row in self.windows:
            for field in ("start_utc", "end_utc", "available_at_utc"):
                row[field] = row[field].replace("2019-11-", "2019-10-")
        self.request["cutoff_utc"] = self.windows[-1]["end_utc"]
        self.save()
        with patch("ml.retraining.performance_start.prepare_cutoff_request") as builder:
            with self.assertRaisesRegex(ValueError, "November"):
                self.prepare()
            builder.assert_not_called()
        self.assertFalse(self.case.output.exists())

    def test_unset_policy_or_injected_decision_cannot_release_a_request(self):
        missing = {k: v for k, v in self.targets.items() if k != "T-DRIFT-01"}
        with self.assertRaisesRegex(ValueError, "T-DRIFT-01"):
            self.prepare(missing)
        with self.assertRaisesRegex(ValueError, "T-DRIFT-01"):
            self.prepare({**self.targets, "T-DRIFT-01": {}})
        self.request["performance_input"]["trigger"] = True
        with self.assertRaisesRegex(ValueError, "performance report"):
            self.prepare()
        self.assertFalse(self.case.output.exists())

    def test_reject_different_current_model_or_earlier_cutoff(self):
        self.request["previous_cutoff_utc"] = self.request["cutoff_utc"]
        with self.assertRaisesRegex(ValueError, "already covered"):
            self.prepare()
        self.request["previous_cutoff_utc"] = "2019-11-26T23:00:00Z"
        with self.assertRaisesRegex(ValueError, "not due"):
            self.prepare()
        self.request["models"]["rec_model"]["current_version"] = "another"
        with self.assertRaisesRegex(ValueError, "current recommendation"):
            self.prepare()
        self.assertFalse(self.case.output.exists())

    def test_report_must_match_current_relation_and_ranking_before_request(self):
        bundle = self.sources["rec_model"]["current_bundle"]
        for change in ({"retriever_version": "other"}, {"mode": "hybrid"}):
            with self.subTest(change=change), patch.dict(bundle, change):
                with self.assertRaisesRegex(ValueError, "current bundle"):
                    self.prepare()
        self.assertFalse(self.case.output.exists())
        self.case.train.assert_not_called()

    def test_general_request_checks_bundle_before_writing_manifests(self):
        bundle = self.sources["rec_model"]["current_bundle"]
        for change in ({"version": "other"}, {"retriever_version": "other"}, {"mode": "hybrid"}):
            with self.subTest(change=change), patch.dict(bundle, change):
                with self.assertRaisesRegex(ValueError, "current bundle"):
                    pair.prepare_cutoff_request(self.request, self.sources, self.objects, "fixture", targets=self.targets)
                self.assertFalse(self.case.output.exists())
        self.case.train.assert_not_called()

    def test_both_workers_reject_another_valid_report_scope_after_preparation(self):
        built = self.prepare()["request"]
        self.mode["retriever_version"] = "other"
        for window in self.windows:
            window.update(self.mode)
        self.save()
        built["performance_input"] = self.request["performance_input"]
        for model in pair.MODELS:
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, "current bundle"):
                model_run_inputs(self.case.projected(model, built), self.case.audit, self.targets)
        self.case.train.assert_not_called()

    def test_unpaired_request_or_missing_label_never_starts_the_worker(self):
        projected = self.case.projected("rec_model", self.request)
        with self.assertRaisesRegex(ValueError, "paired"):
            model_run_inputs(projected, self.case.audit, self.targets)
        self.sources["conversion_model"]["worker_inputs"]["team_labels"]["sha256"] = "1" * 64
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse((self.case.output / self.request["run_id"] / "inputs" / "request.json").exists())
        self.case.train.assert_not_called()
