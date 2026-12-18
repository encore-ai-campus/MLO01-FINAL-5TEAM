"""Small synthetic rows only. These are not team replay measurements."""

from datetime import datetime, timedelta
import json
from math import log2
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ml.conversion_model.evaluation.replay import purchase_report
from ml.conversion_model.evaluation.session_metrics import evaluate
from ml.conversion_model.storage import digest
from ml.rec_model.evaluation.replay import recommendation_report
from ml.replay_evaluation import evaluate_replay, main
from ml.retraining.steps import utc


START = "2019-11-01T00:00:00Z"
END = "2019-12-01T00:00:00Z"
RUN = "synthetic-evaluation"
PERIOD = (utc(START), utc(END))


def prediction(i, index=0):
    label = int(i < 10)
    return {"source": "replay", "replay_run_id": RUN, "prediction_id": f"synthetic-{i}-{index}",
            "user_id": str(i), "visit_id": str(i), "model_version": "synthetic-conversion",
            "request_id": None, "prediction_probability": 0.4 if i % 2 else 0.2,
            "predicted_at": utc(START), "status": "final", "label": label, "reason": None,
            "visit_closed_at": utc("2019-11-01T00:40:00Z"),
            "first_purchase_after_prediction_at": utc("2019-11-01T00:10:00Z") if label else None}


def recommendation(i):
    log = {"record_type": "replay_recommendation", "schema_version": "1", "status": "ok",
           "http_status": 200, "is_fallback": False, "source": "replay", "replay_run_id": RUN,
           "request_id": f"request-{i}", "session_id": "s", "user_id": "u", "replay_at": START,
           "rec_model_version": "synthetic-rec", "retriever_version": "synthetic-relations",
           "ranking_mode": "cart_recent_purchase_popularity", "recommendations": ["2", "1"]}
    label = {k: log[k] for k in ("request_id", "source", "replay_run_id", "session_id", "user_id")}
    label.update(request_time_utc=START, status="final", eligible_purchase_ids=["1"],
                 confirmed_at_utc="2019-11-01T00:40:00Z")
    return log, label


def comparison_pair(i, user="u"):
    row, label = recommendation(i)
    row["user_id"] = label["user_id"] = user
    label["baseline_query"] = {"request_id": row["request_id"], "as_of_utc": START,
                               "retriever_version": row["retriever_version"],
                               "items": list(range(11, 0, -1)), "cf_scores": [1] * 11, "popular": [11]}
    label["purchases"] = [{"event_id": user + "-1", "product_id": "1",
                           "event_time_utc": "2019-11-01T00:01:00Z", "price": 12.34}]
    return row, label


def compare(*pairs):
    rows, labels = zip(*pairs)
    return recommendation_report(rows, reversed(labels), replay_run_id=RUN, period=PERIOD,
                                 compare_baselines=True)


class ReplayEvaluationTests(unittest.TestCase):
    def test_baselines_share_requests_and_resample_users_not_rows(self):
        report = compare(comparison_pair(1), comparison_pair(2), comparison_pair(3, "v"))
        model = report["models"][0]
        self.assertEqual(model["valid_purchase_requests"], 3)
        table = model["comparison"]
        self.assertEqual(table["model"]["recall_at_10"], {"value": 1, "meets_target": True})
        self.assertEqual(table["model"]["recorded_price_sum"], "24.68")
        self.assertEqual(table["popular"]["matched_purchases"], 0)
        self.assertEqual(table["cf"]["ndcg_at_10"]["value"], 1)
        for metric in ("recall_at_10", "ndcg_at_10"):
            delta = table["popular"][metric]["model_minus_baseline"]
            self.assertEqual(delta["users"], 2)
            self.assertTrue(delta["superior"])
            self.assertFalse(table["cf"][metric]["model_minus_baseline"]["superior"])
        self.assertEqual(table["cf"]["recall_at_10"]["model_minus_baseline"]["ci95"], [0, 0])

    def test_count_events_once_across_versions_and_keep_unpriced_hits(self):
        first, second = comparison_pair(1), comparison_pair(2)
        second[0]["rec_model_version"] = "other"
        for _, label in (first, second):
            event = label["purchases"][0]
            label["purchases"].extend([dict(event, event_id="free", price=0),
                                       dict(event, event_id="missing", price=None),
                                       dict(event, event_id="repeat", price=0.01)])
        report = compare(first, second)
        totals = report["distinct_purchase_totals"]
        self.assertEqual(totals["model"], {"recorded_price_sum": "12.35", "matched_purchases": 4,
                                           "excluded_prices": 2})
        self.assertEqual(totals["model"], totals["cf"])
        for model in report["models"]:
            self.assertEqual(model["recall_at_10"], 1)
            self.assertIsNone(model["comparison"]["popular"]["recall_at_10"]["model_minus_baseline"]["superior"])

    def test_check_full_coverage_and_use_only_top_ten(self):
        row, label = comparison_pair(1)
        label["eligible_purchase_ids"] = ["11"]
        label["purchases"][0].update(product_id="11", price=None)
        table = compare((row, label))["models"][0]["comparison"]
        self.assertEqual(table["cf"]["recall_at_10"]["value"], 0)
        self.assertEqual(table["popular"]["recall_at_10"]["value"], 1)
        self.assertEqual(table["popular"]["excluded_prices"], 1)
        self.assertFalse(table["model"]["ndcg_at_10"]["meets_target"])
        with self.assertRaises(ValueError):
            compare(comparison_pair(2), recommendation(3))
        with self.assertRaises(ValueError):
            compare((row, dict(label, purchases=[])))

    def test_reject_mismatched_baselines_and_bad_scores(self):
        row, label = comparison_pair(1)
        for changes in ({"request_id": "other"}, {"as_of_utc": END}, {"retriever_version": "other"},
                        {"items": [1, 1]}, {"popular": [True]}, {"cf_scores": []},
                        {"cf_scores": [False] * 11}, {"cf_scores": [float("nan")] * 11}):
            label2 = dict(label, baseline_query={**label["baseline_query"], **changes})
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                compare((row, label2))

    def test_reject_conflicting_prices_wrong_products_and_invalid_event_order(self):
        row, label = comparison_pair(1)
        event = label["purchases"][0]
        for changes in ({"price": -1}, {"price": True}, {"product_id": "3"},
                        {"event_time_utc": START}, {"event_time_utc": END}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                compare((row, dict(label, purchases=[{**event, **changes}])))
        with self.assertRaises(ValueError):
            compare((row, dict(label, purchases=[event, event])))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            compare(comparison_pair(2), (row, dict(label, purchases=[dict(event, price=2)])))
        event.update(event_time_utc=START, order=2)
        self.assertEqual(compare((row, dict(label, request_order=1)))["models"][0]["recall_at_10"], 1)

    def test_no_result_on_missing_or_ineligible_baseline_data(self):
        row, label = comparison_pair(1)
        label["confirmed_at_utc"] = END
        with self.assertRaisesRegex(ValueError, "No eligible"):
            compare((row, label))
        with self.assertRaises(ValueError):
            recommendation_report([row], [label], replay_run_id=RUN, period=PERIOD, compare_baselines="false")
        self.assertNotIn("comparison", recommendation_report([row], [label], replay_run_id=RUN,
                                                             period=PERIOD)["models"][0])

    def test_tied_probabilities_match_canonical_visit_metrics_and_row_ap(self):
        rows, standard, scores = [], [], {}
        for i in range(17):
            for j in range(i % 3 + 1):
                row = prediction(i, j)
                rows.append(row)
                scores[row["prediction_id"]] = row["prediction_probability"]
                standard.append({**row, "session_id": row["visit_id"], "event_time_utc": START,
                                 "sequence": j, "cart_count": 0})
        report = purchase_report(reversed(rows), replay_run_id=RUN, period=PERIOD)["models"][0]
        def ap(values):
            return evaluate(values, {"actual": scores}, cart_rates_without_with=(0.1, 0.3))["models"]["actual"]
        expected = ap(standard)
        self.assertEqual(report["sessions"], 17)
        for name in ("session_weighted_ap", "session_weighted_brier"):
            self.assertAlmostEqual(report[name], expected[name])
        row_ap = ap([{**x, "session_id": x["prediction_id"]} for x in standard])["session_weighted_ap"]
        self.assertAlmostEqual(report["prediction_ap"], row_ap)
        for observed, wanted in zip(report["calibration_per_prediction"], expected["calibration_per_prediction"]):
            self.assertEqual(observed["rows"], wanted["rows"])
            if wanted["rows"]:
                for name in ("purchase_rate", "mean_probability"):
                    self.assertAlmostEqual(observed[name], wanted[name])

    def test_mixed_export_keeps_all_rows_and_never_scores_web_predictions(self):
        web = dict(prediction(40), source="web", status="excluded", reason="web", label=None,
                   visit_closed_at=None, first_purchase_after_prediction_at=None)
        replay = [prediction(i) for i in range(14)]
        expected = purchase_report(replay, replay_run_id=RUN, period=PERIOD)
        rows = [dict(row, snapshot_id="snapshot-1", fixture_only=False) for row in [web, *replay]]
        actual = purchase_report(rows, replay_run_id=RUN, period=PERIOD)
        self.assertEqual(actual["models"], expected["models"])
        self.assertEqual(actual["counts"], {"scored": 14, "web_excluded": 1})

    def test_malformed_web_exclusion_cannot_hide_data_errors(self):
        web = dict(prediction(11), source="web", status="excluded", reason="web", label=None,
                   visit_closed_at=None, first_purchase_after_prediction_at=None)
        for change in ({"reason": None}, {"reason": "other"}, {"status": "pending"}, {"label": 0},
                       {"visit_closed_at": utc(END)}, {"first_purchase_after_prediction_at": utc(START)},
                       {"fixture_only": True}, {"replay_run_id": "other"}, {"predicted_at": utc(END)},
                       {"prediction_id": prediction(1)["prediction_id"]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                purchase_report([prediction(1), {**web, **change}], replay_run_id=RUN, period=PERIOD)

    def test_reject_mixed_or_missing_export_snapshot(self):
        tagged = dict(prediction(1), snapshot_id="snapshot-1")
        for change in ({}, {"snapshot_id": "snapshot-2"}, {"snapshot_id": ""}, {"snapshot_id": None}):
            for rows in ([tagged, {**prediction(2), **change}], [{**prediction(2), **change}, tagged]):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    purchase_report(rows, replay_run_id=RUN, period=PERIOD)

    def test_reject_conflicting_spark_session_in_same_visit(self):
        first = dict(prediction(1), session_id="1", snapshot_id="snapshot-1", fixture_only=False)
        for session in ("other", "", None):
            for close in (first["visit_closed_at"], utc(END)):
                second = dict(first, prediction_id="second", session_id=session, visit_closed_at=close)
                with self.subTest(session=session, close=close), self.assertRaisesRegex(ValueError, "session_id"):
                    purchase_report([first, second], replay_run_id=RUN, period=PERIOD)

    def test_reject_conflicting_visit_closures_before_boundary_filter(self):
        first = dict(prediction(11), predicted_at=utc("2019-11-30T23:29:55Z"),
                     visit_closed_at=utc("2019-11-30T23:59:56Z"))
        for close in ("2019-11-30T23:59:57Z", END, "2019-12-01T00:00:01Z"):
            second = dict(first, prediction_id="second", model_version="other", visit_closed_at=utc(close))
            for rows in ([first, second], [second, first]):
                with self.subTest(close=close, rows=rows), self.assertRaisesRegex(ValueError, "visit"):
                    purchase_report(iter(rows), replay_run_id=RUN, period=PERIOD)

    def test_consistent_visit_keeps_model_and_confirmation_boundaries_separate(self):
        first = dict(prediction(1), session_id="1")
        second = dict(first, prediction_id="second", model_version="other",
                      visit_closed_at=first["visit_closed_at"].isoformat())
        delayed = dict(first, prediction_id="delayed", model_version="delayed", confirmed_at_utc=utc(END))
        rows = [first, second, delayed]
        report = purchase_report(rows, replay_run_id=RUN, period=PERIOD)
        self.assertEqual(report["counts"], {"scored": 2, "boundary": 1})
        self.assertEqual({m["model_version"]: m["prediction_rows"] for m in report["models"]},
                         {"synthetic-conversion": 1, "other": 1})
        boundary = [dict(row, visit_closed_at=utc(END)) for row in rows]
        self.assertEqual(purchase_report(boundary, replay_run_id=RUN, period=PERIOD),
                         {"counts": {"boundary": 3}, "models": []})

    def test_pending_and_excluded_and_boundary_do_not_become_negatives(self):
        rows = [{**prediction(i), "status": s, "reason": "synthetic", "label": None}
                for i, s in enumerate(["pending", "excluded"])]
        rows.extend([{**prediction(2), "visit_closed_at": utc(END)}, prediction(3)])
        result = purchase_report(rows, replay_run_id=RUN, period=PERIOD)
        self.assertEqual(result["counts"], dict(scored=1, pending=1, excluded=1, boundary=1))
        self.assertIsNone(result["models"][0]["session_weighted_ap"])
        self.assertEqual(result["models"][0]["purchase_sessions"], 1)

    def test_reject_ambiguous_input_and_wrong_run(self):
        valid = prediction(1)
        for change in ({"replay_run_id": "other"}, {"fixture_only": True}, {"source": "human_demo"},
                       {"prediction_probability": float("nan")}, {"status": "pending"},
                       {"first_purchase_after_prediction_at": utc(START)}, {"predicted_at": utc(END)},
                       {"predicted_at": datetime(2019, 11, 1)}, {"user_id": "different"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                purchase_report([valid, {**prediction(1, 1), **change}], replay_run_id=RUN, period=PERIOD)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            purchase_report([valid, valid], replay_run_id=RUN, period=PERIOD)

    def test_final_negative_requires_processing_strictly_past_closure_if_supplied(self):
        row = prediction(10)
        closed = row["visit_closed_at"]
        for value in (closed - timedelta(seconds=1), closed, None, closed.replace(tzinfo=None)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                purchase_report([dict(row, complete_before_utc=value)], replay_run_id=RUN, period=PERIOD)
        for valid in (row, dict(row, complete_before_utc=closed + timedelta(seconds=1)),
                      dict(row, complete_before_utc=END), dict(prediction(0), complete_before_utc=None)):
            with self.subTest(row=valid):
                result = purchase_report([valid], replay_run_id=RUN, period=PERIOD)
                self.assertEqual(result["counts"]["scored"], 1)

    def test_one_retriever_per_deployment_only_for_normal_responses(self):
        rows, labels = zip(*(recommendation(i) for i in range(2)))
        other = dict(rows[1], retriever_version="other")
        for order in ([rows[0], other], [other, rows[0]]):
            with self.assertRaisesRegex(ValueError, "Conflicting retriever"):
                recommendation_report(order, labels, replay_run_id=RUN, period=PERIOD)
        for alternate in (dict(other, rec_model_version="second"),
                          dict(rows[1], rec_model_version="second"),
                          dict(rows[1], ranking_mode="protected_interest_then_lightgbm", ranker_version="a" * 64)):
            result = recommendation_report([rows[0], alternate], labels, replay_run_id=RUN, period=PERIOD)
            self.assertEqual(len(result["models"]), 2)
        for alternate in (dict(other, status="fallback", is_fallback=True),
                          dict(other, status="error", http_status=503)):
            result = recommendation_report([rows[0], alternate], labels, replay_run_id=RUN, period=PERIOD)
            self.assertEqual(result["models"][0]["normal_requests"], 1)

    def test_hybrid_requires_one_ranker_digest_per_deployment(self):
        rows, labels = zip(*(recommendation(i) for i in range(2)))
        for row in rows:
            row.update(ranking_mode="protected_interest_then_lightgbm", ranker_version="a" * 64)
        report = recommendation_report(rows, labels, replay_run_id=RUN, period=PERIOD)
        self.assertEqual(report["models"][0]["normal_requests"], 2)
        for bad in (None, "invalid", "b" * 64):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                recommendation_report([rows[0], dict(rows[1], ranker_version=bad)], labels,
                                      replay_run_id=RUN, period=PERIOD)
        rows[1].update(rec_model_version="new", ranker_version="b" * 64)
        self.assertEqual(len(recommendation_report(rows, labels, replay_run_id=RUN, period=PERIOD)["models"]), 2)

    def test_optional_items_must_match_the_returned_order_and_integer_ranks(self):
        row, label = recommendation(1)
        row["items"] = [{"item_id": "2", "rank": 1}, {"item_id": "1", "rank": 2}]
        self.assertEqual(recommendation_report([row], [label], replay_run_id=RUN, period=PERIOD)["counts"]["normal"], 1)
        for rank in (True, 1.0, 2, None):
            with self.subTest(rank=rank), self.assertRaises(ValueError):
                row["items"][0]["rank"] = rank
                recommendation_report([row], [label], replay_run_id=RUN, period=PERIOD)
        with self.assertRaises(ValueError):
            recommendation_report([dict(row, items=None, ranker_version="a" * 64)], [label],
                                  replay_run_id=RUN, period=PERIOD)

    def test_empty_ranked_response_counts_without_credit_for_fallback(self):
        rows, labels = zip(*(recommendation(i) for i in range(6)))
        rows[1]["recommendations"] = []
        rows[2].update(status="fallback", is_fallback=True)
        rows[3].update(status="error", http_status=503)
        labels[4].update(eligible_purchase_ids=[])
        labels[5].update(eligible_purchase_ids=None, status="pending", reason="open")
        result = recommendation_report(rows, reversed(labels), replay_run_id=RUN, period=PERIOD, period_seconds=3600)
        self.assertEqual(result["counts"], {"normal": 4, "fallback": 1, "error": 1})
        model = result["models"][0]
        self.assertEqual((model["valid_purchase_requests"], model["without_purchase"], model["pending"]), (2, 1, 1))
        self.assertEqual(model["recall_at_10"], 0.5)
        self.assertAlmostEqual(model["ndcg_at_10"], 0.5 / log2(3))
        self.assertNotIn("candidate_recall", model)
        self.assertEqual(result["windows"][0]["ndcg_at_10"], model["ndcg_at_10"])

    def test_reject_missing_duplicate_or_unrelated_response_and_label(self):
        row, truth = recommendation(1)
        for records, labels in (([], [truth]), ([row], []), ([row, row], [truth]), ([row], [truth, truth]),
                                ([dict(row, user_id="other")], [truth]), ([row], [dict(truth, request_time_utc=END)]),
                                ([dict(row, is_fallback=True)], [truth]), ([dict(row, replay_run_id="other")], [truth]),
                                ([dict(row, recommendations=["1", "1"])], [truth]),
                                ([dict(row, items=[])], [truth]), ([row], [dict(truth, confirmed_at_utc=START)])):
            with self.subTest(records=records), self.assertRaises(ValueError):
                recommendation_report(records, labels, replay_run_id=RUN, period=PERIOD)

    def test_keeps_versions_and_unavailable_truth_separate(self):
        rows, truth = zip(*(recommendation(i) for i in (1, 2)))
        rows[1]["rec_model_version"] = "synthetic-second"
        truth[1]["confirmed_at_utc"] = END
        result = recommendation_report(rows, truth, replay_run_id=RUN, period=PERIOD, period_seconds=3600)
        self.assertEqual(len(result["models"]), 2)
        self.assertEqual(result["models"][1]["boundary"], 1)
        self.assertIsNone(result["models"][1]["recall_at_10"])

    def test_read_team_prediction_parquet_and_protect_all_files(self):
        from reco.prediction_labels import write_labels
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {}
            for name, row in zip(("recommendations", "recommendation_truth"), comparison_pair(1)):
                path = root / (name + ".jsonl")
                path.write_bytes((json.dumps(row) + "\n").encode())
                files[name] = {"path": path.name, "rows": 1, "sha256": digest(path)}
            labels = root / "labels.parquet"
            write_labels([prediction(1)], labels)
            files["prediction_labels"] = {"path": labels.name, "rows": 1, "sha256": digest(labels)}
            plan = {"replay_run_id": RUN, "period_utc": [START, END], "inputs": files}
            spec, out = root / "plan.json", root / "report.json"
            spec.write_bytes(json.dumps(plan).encode())
            args = ["evaluate", "--manifest", str(spec), "--sha256", digest(spec), "--output", str(out)]
            with patch("sys.argv", args):
                main()
            self.assertEqual(json.loads(out.read_bytes())["conversion"]["counts"]["scored"], 1)
            self.assertNotIn(b"\r", out.read_bytes())
            self.assertFalse(json.loads(out.read_bytes())["comparison_requested"])
            plan["compare_baselines"] = True
            spec.write_bytes(json.dumps(plan).encode())
            result = evaluate_replay(spec, digest(spec))
            self.assertEqual(result["recommendation"]["distinct_purchase_totals"]["model"]["matched_purchases"], 1)
            with self.assertRaisesRegex(ValueError, "manifest checksum"):
                evaluate_replay(spec, "a" * 64)
            with self.assertRaisesRegex(ValueError, "recommendation JSONL"):
                spec.write_bytes(json.dumps({**plan, "inputs": {**files, "recommendation_truth":
                    {**files["recommendation_truth"], "path": "input.parquet"}}}).encode())
                evaluate_replay(spec, digest(spec))
            for field in files:
                changed = {**files, field: {**files[field], "rows": 2}}
                spec.write_bytes(json.dumps({**plan, "inputs": changed}).encode())
                with self.assertRaisesRegex(ValueError, "row count"):
                    evaluate_replay(spec, digest(spec))
            spec.write_bytes(json.dumps({**plan, "period_utc": [END, "2020-01-01T00:00:00Z"]}).encode())
            with self.assertRaisesRegex(ValueError, "December"):
                evaluate_replay(spec, digest(spec))
            spec.write_bytes(json.dumps(plan).encode())
            labels.write_bytes(labels.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "checksum"):
                evaluate_replay(spec, digest(spec))
