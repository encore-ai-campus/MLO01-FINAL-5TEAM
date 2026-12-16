"""Tiny real ranker and rule/LightGBM comparison on locally reconstructed synthetic requests."""

from datetime import datetime, timezone
from hashlib import sha256
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from ml.retraining.recommendation_stages import RecommendationStages, rankable_event_time, reconstructed_query
from ml.retraining.steps import load_targets, recommendation_decision, utc
from ml.retraining.tests.test_steps import request, selection


class FixtureQueries:
    def __init__(self, layout):
        if layout == "dev":
            from reco.core import Event, FEATURES
            from reco.team_replay import load_policy
            from ml.rec_model.price_policy import PriceState, PRICE_POLICY, request_candidates
            from ml.rec_model.hybrid_replay import attach_context
        else:
            from ml.rec_model.contracts import Event, FEATURES
            from ml.rec_model.workflows.team_replay import load_policy
            from ml.rec_model.price_inputs import PriceState, PRICE_POLICY
            from ml.rec_model.inference import request_candidates
            from ml.rec_model.models.lightgbm.hybrid_replay import attach_context
        self.event = Event
        self.state = PriceState
        self.candidates = request_candidates
        self.attach = attach_context
        self.names = FEATURES
        self.policy = PRICE_POLICY
        self.cfg = load_policy()
        self.cutoff = int(utc("2019-11-15T00:00:00Z").timestamp())
        self.split = self.cutoff - 86400

    def sample_users(self, context):
        return {str(i) for i in range(1, 61)}

    def sample_sha(self):
        return sha256(("\n".join(sorted(self.sample_users(None))) + "\n").encode()).hexdigest()

    def evaluation_period(self, context):
        return ["2019-11-15T00:00:00Z", "2019-11-15T06:00:00Z"]

    def query(self, user, ts, relation, price=0.):
        state = self.state(self.cfg)
        rows = []
        for seq, item in enumerate((10, 20, 30, 40)):
            event = self.event(str(seq), ts - 8 + seq, seq, "fixture", 99, item, 0, None, None,
                               float(item), "seed", "seed")
            state.observe(event)
            rows.append((event, "seed"))
        event = self.event("cart-" + str(user), ts, 4, "fixture", user, 10, 1, None, None, price,
                           str(user), str(user))
        state.observe(event)
        neighbors = {10: [(20, .9), (30, .6)]} if relation == "rel-new" else {10: [(30, .9), (20, .6)]}
        rows.append((event, str(user)))
        from ml.rec_model.price_inputs.team_training import prepare_team_training_request
        _, query = prepare_team_training_request(rows, event.event_id, self.cfg, neighbors,
            browser_purchases=(), interest_batches=())
        self.attach(state, event, query)
        purchase = self.event("buy-" + str(user), ts + 1, 5, "fixture", user, 20, 2, None, None, 20.,
                              str(user), str(user))
        query.update(team_input={"rows": rows, "config": self.cfg, "neighbors": neighbors,
                                 "browser_purchases": (), "interest_batches": ()}, session_id=str(user),
                     request_id=event.event_id, user=user, as_of=ts, truth_final_at=ts + 2, truth={20},
                     last_raw_session_event_utc=datetime.fromtimestamp(purchase.ts, timezone.utc).isoformat(),
                     retriever_version=relation, retriever_ready_at=ts - 100, feature_names=self.names,
                     price_policy=self.policy)
        return query

    def fit_queries(self, context, selected):
        return ([self.query(i, self.split - 500 + i, "rel-historical") for i in range(1, 41)],
                [self.query(i, self.split + i, "rel-historical") for i in range(41, 53)],
                "2019-11-14T00:00:00Z")

    def current_bundle(self, context):
        return {"version": context["current_version"], "mode": "rules", "retriever_version": "rel-old",
                "ready_at": self.cutoff - 1}

    def evaluation_queries(self, context, previous, proposed):
        return ((self.query(i, self.cutoff + i, previous), self.query(i, self.cutoff + i, proposed))
                for i in range(53, 57))


class RecommendationStageTests(unittest.TestCase):
    def setUp(self):
        default_layout = "dev" if find_spec("ml.rec_model.ranking_training") is not None else "local"
        self.layout = os.environ.get("ML_RETRAIN_TEST_LAYOUT", default_layout)
        self.data = FixtureQueries(self.layout)
        self.out = Path(self.enterContext(TemporaryDirectory()))
        self.worker = RecommendationStages(self.out, self.data, layout=self.layout, repeats=20)
        self.context = request("rec_model")
        self.selected = selection(self.context)
        self.selected["sample_user_list_sha256"] = self.data.sample_sha()

    def test_missing_or_invalid_training_commit_stops_before_input_or_fit(self):
        for value in (None, "", "a6323a8", "x" * 40):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "full training Git commit"):
                self.worker.train({**self.context, "code_version": value}, self.selected, "rel-new")
        self.assertFalse((self.out / "candidate").exists())

    def test_real_lightgbm_and_paired_evaluation(self):
        query = self.data.query(1, self.data.cutoff, "rel-new", 0.)
        null = self.data.query(1, self.data.cutoff, "rel-new", None)
        self.assertEqual(query["items"], null["items"])
        np.testing.assert_array_equal(query["features"], null["features"])
        self.assertEqual(query["features"][query["items"].index(10), self.data.names.index("price_missing")], 1.)
        candidate = self.worker.train(self.context, self.selected, "rel-new")
        manifest = json.loads((self.out / "candidate/training.json").read_bytes())
        self.assertEqual(manifest["ranker_sha256"], sha256((self.out / "candidate/ranker.txt").read_bytes()).hexdigest())
        self.assertEqual(manifest["code_version"], self.context["code_version"])
        self.assertEqual(manifest["train_cutoff_time_utc"], "2019-11-13T23:52:21+00:00")
        self.assertEqual(manifest["input_timing"]["training"]["last_fitted_request_time_utc"],
                         "2019-11-13T23:52:20+00:00")
        self.assertEqual(manifest["input_timing"]["validation"]["last_fitted_request_time_utc"],
                         "2019-11-14T00:00:52+00:00")
        self.assertEqual(manifest["input_timing"]["validation"]["last_raw_session_event_for_rankable_groups_utc"],
                         "2019-11-14T00:00:53+00:00")
        self.assertEqual(manifest["input_timing"]["training"]["last_raw_event_request_id"], "cart-40")
        self.assertEqual(manifest["input_timing"]["validation"]["last_raw_event_request_id"], "cart-52")
        with self.assertRaisesRegex(ValueError, "different inputs"):
            self.worker.train({**self.context, "code_version": "b" * 40}, self.selected, "rel-new")
        self.assertEqual(manifest["price_policy"], "zero-as-missing-v1")
        self.assertEqual(len(manifest["features"]), 18)
        self.assertEqual(manifest["fit"]["groups"], 40)
        self.assertEqual(manifest["fit"]["validation_groups"], 12)
        self.assertGreater(manifest["probe_distinct_scores"], 1)
        with patch.object(self.data, "evaluation_period", return_value=["2019-11-15T00:00:00Z", "2019-11-15T00:30:00Z"]):
            with self.assertRaisesRegex(ValueError, "one demo replay cycle"):
                self.worker.compare(self.context, candidate)
        self.assertFalse((self.out / "evaluation").exists())
        report = self.worker.compare(self.context, candidate)
        self.assertEqual(report["bundle"]["ndcg"]["requests_with_truth"], 4)
        self.assertEqual(report["bundle"]["ndcg"]["comparison"]["users"], 4)
        self.assertEqual(len({report[key]["population_sha256"] for key in ("ranking", "bundle", "relation")}), 1)
        decision = recommendation_decision(report, load_targets())
        self.assertEqual(decision, "defer")
        self.assertEqual(report, json.loads((self.out / "evaluation/report.json").read_bytes()))
        with patch.object(self.data, "evaluation_period", return_value=tuple(report["evaluation_period_utc"])), \
             patch("lightgbm.Booster.predict", side_effect=AssertionError("unexpected refit or reranking")), \
             patch("ml.rec_model.evaluation.comparison.paired_interval", side_effect=AssertionError("unexpected reevaluation")):
            self.assertEqual(self.worker.train(self.context, self.selected, "rel-new"), candidate)
            self.assertEqual(self.worker.compare(self.context, candidate), report)
        with self.assertRaisesRegex(ValueError, "different inputs"):
            self.worker.train({**self.context, "run_id": "different"}, self.selected, "rel-new")
        with self.assertRaisesRegex(ValueError, "different inputs"):
            self.worker.train(self.context, self.selected, "rel-another")
        self.worker.seed += 1
        with self.assertRaisesRegex(ValueError, "evaluation files or frozen inputs differ"):
            self.worker.compare(self.context, candidate)
        self.worker.seed -= 1
        (self.out / "evaluation/old_rules.jsonl").write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "evaluation files"):
            self.worker.compare(self.context, candidate)
        path = self.out / "candidate/ranker.txt"
        with path.open("ab") as handle:
            handle.write(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.worker.train(self.context, self.selected, "rel-new")
        if evidence := os.environ.get("ML_RETRAIN_RANK_EVIDENCE"):
            with Path(evidence).open("x", encoding="utf-8") as fh:
                json.dump({"layout": self.layout, "synthetic": True, "fit": manifest,
                           "heldout_requests": 4, "price_zero_matches_null": True, "decision": decision,
                           "comparisons": report}, fh, ensure_ascii=False, indent=2)

    def test_provider_arrays_must_match_team_candidate_path(self):
        for fault in ("missing", "feature", "order", "source", "extra", "session", "time"):
            train, valid, split = self.data.fit_queries(self.context, self.selected)
            q = train[0]
            if fault == "missing":
                del q["team_input"]
            elif fault == "feature":
                q["features"][0, 0] += 1
            elif fault == "order":
                q["items"] = list(reversed(q["items"]))
            elif fault == "source":
                q["sources"][q["items"][0]] = ["purchase_popular"]
            elif fault == "extra":
                q["extra_features"][0, 0] += 1
            elif fault == "session":
                q["session_id"] = "other"
            else:
                q["as_of"] += 1
            with self.subTest(fault=fault), patch.object(self.data, "fit_queries", return_value=(train, valid, split)):
                with self.assertRaisesRegex(ValueError, "team reconstruction|Reconstructed"):
                    self.worker.train(self.context, self.selected, "rel-new")
            self.assertFalse((self.out / "candidate").exists())

    def test_empty_evaluation_defers_and_reuses_zero_count_report(self):
        candidate = self.worker.train(self.context, self.selected, "rel-new")
        with patch.object(self.data, "evaluation_queries", return_value=[]):
            report = self.worker.compare(self.context, candidate)
            self.assertEqual(self.worker.compare(self.context, candidate), report)
        self.assertEqual(recommendation_decision(report, load_targets()), "defer")
        for arm in ("relation", "ranking", "bundle"):
            self.assertEqual(report[arm]["ndcg"]["requests"], 0)
            self.assertEqual(report[arm]["ndcg"]["comparison"],
                             {"unit": "user", "users": 0, "mean_delta": None, "ci95": [None, None]})
        # The task graph must neither register nor switch a candidate on the empty report.
        from types import SimpleNamespace
        from unittest.mock import Mock
        from ml.retraining.airflow_tasks import add_model_tasks
        from ml.retraining.tests.test_steps import quality
        sdk = SimpleNamespace(task=lambda fn=None, **kw: fn if fn is not None else (lambda decorated: decorated), task_group=lambda **kw: lambda f: f,
                              get_current_context=lambda: {"dag": SimpleNamespace(max_active_runs=1)})
        worker = Mock()
        worker.training_input.return_value = self.selected
        worker.train.return_value = candidate
        worker.compare.return_value = report
        with patch.dict(sys.modules, {"airflow.sdk": sdk}), patch("ml.retraining.airflow_tasks.claim_training_cutoff"):
            self.assertEqual(add_model_tasks("rec_model", self.context, quality(), load_targets(), worker), "defer")
        worker.register_candidate.assert_not_called()
        worker.switch.assert_not_called()

    def test_training_and_validation_cannot_consume_december(self):
        train, valid, split = self.data.fit_queries(self.context, self.selected)
        for changed in ("2019-12-01T00:00:01Z", "2019-12-02T00:00:00Z"):
            with self.assertRaisesRegex(ValueError, "reserved December"):
                self.worker.train({**self.context, "cutoff_utc": changed}, self.selected, "rel-new")
        with patch.object(self.data, "fit_queries", return_value=(train, valid, "2019-12-01T00:00:00Z")):
            with self.assertRaisesRegex(ValueError, "distinct training"):
                self.worker.train(self.context, self.selected, "rel-new")
        self.assertFalse((self.out / "candidate").exists())

    def test_evaluation_arrays_must_match_serving_and_retry_pins_raw_evidence(self):
        candidate = self.worker.train(self.context, self.selected, "rel-new")
        pairs = list(self.data.evaluation_queries(self.context, "rel-old", "rel-new"))
        pairs[0][1]["features"][0, 0] += 1
        with patch.object(self.data, "evaluation_queries", return_value=pairs):
            with self.assertRaisesRegex(ValueError, "team reconstruction"):
                self.worker.compare(self.context, candidate)
        self.assertFalse((self.out / "evaluation").exists())
        train, valid, split = self.data.fit_queries(self.context, self.selected)
        # Change a seed event ID without changing the current query's feature values.
        from dataclasses import replace
        event, session = train[0]["team_input"]["rows"][0]
        train[0]["team_input"]["rows"][0] = (replace(event, event_id="changed-seed"), session)
        with patch.object(self.data, "fit_queries", return_value=(train, valid, split)):
            with self.assertRaisesRegex(ValueError, "different inputs"):
                self.worker.train(self.context, self.selected, "rel-new")

    def test_training_time_requires_matching_raw_evidence(self):
        with self.assertRaisesRegex(ValueError, "differs from actual"):
            self.worker.train(self.context, {**self.selected, "last_training_event_utc": "2019-11-14T23:00:00Z"}, "rel-new")
        train, valid, split = self.data.fit_queries(self.context, self.selected)
        with patch.object(self.data, "fit_queries", return_value=(train, valid, split)):
            del train[-1]["last_raw_session_event_utc"]
            with self.assertRaisesRegex(ValueError, "Missing last raw"):
                self.worker.train(self.context, self.selected, "rel-new")
            train[-1]["last_raw_session_event_utc"] = split
            with self.assertRaisesRegex(ValueError, "outside request/label"):
                self.worker.train(self.context, self.selected, "rel-new")
            # A request discarded by the fitter must not move the recorded last action.
            train[-1]["truth"] = set()
            with self.assertRaisesRegex(ValueError, "differs from actual"):
                self.worker.train(self.context, self.selected, "rel-new")
        self.assertFalse((self.out / "candidate").exists())

    def test_rankable_action_time_matches_fitter_group_membership(self):
        q = self.data.query(1, self.data.split - 100, "rel-old")
        self.assertEqual(rankable_event_time(q), utc(q["last_raw_session_event_utc"]))
        for items, truth in (([], set()), (q["items"], set()),
                             (q["items"], {99999999}), (q["items"], set(q["items"]))):
            with self.subTest(items=items, truth=truth):
                self.assertIsNone(rankable_event_time({**q, "items": items, "truth": truth}))

    def test_evaluation_includes_cutoff_and_excludes_end(self):
        candidate = self.worker.train(self.context, self.selected, "rel-new")
        def pair(ts):
            return [(self.data.query(53, ts, "rel-old"), self.data.query(53, ts, "rel-new"))]
        for ts in (self.data.cutoff - 1, self.data.cutoff + 21600, self.data.cutoff + 21600 - 2):
            with patch.object(self.data, "evaluation_queries", return_value=pair(ts)), self.assertRaisesRegex(
                    ValueError, "outside frozen window"):
                self.worker.compare(self.context, candidate)
        with patch.object(self.data, "evaluation_queries", return_value=pair(self.data.cutoff)):
            report = self.worker.compare(self.context, candidate)
        self.assertEqual(report["ranking"]["ndcg"]["requests"], 1)

    def test_label_at_cutoff_and_changed_truth_fail(self):
        source = self.data.fit_queries
        def late(context, selected):
            train, valid, split = source(context, selected)
            valid[-1]["truth_final_at"] = self.data.cutoff
            return train, valid, split
        self.data.fit_queries = late
        with self.assertRaisesRegex(ValueError, "window boundary"):
            self.worker.train(self.context, self.selected, "rel-new")
        self.assertFalse((self.out / "candidate").exists())
        self.data.fit_queries = source
        version = self.worker.train(self.context, self.selected, "rel-new")
        original = self.data.evaluation_queries
        def mismatched(*args):
            for a, b in original(*args):
                b["truth"] = {30}
                yield a, b
        self.data.evaluation_queries = mismatched
        with self.assertRaisesRegex(ValueError, "same evaluation"):
            self.worker.compare(self.context, version)
        self.assertFalse((self.out / "evaluation").exists())


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in {"train", "compare", "sample_sha"}:
        provider = FixtureQueries("dev")
        stages = RecommendationStages(os.environ["ML176_RANK_OUTPUT"], provider, repeats=20)
        args = json.load(sys.stdin)
        result = provider.sample_sha() if sys.argv[1] == "sample_sha" else getattr(stages, sys.argv[1])(*args)
        print(json.dumps(result, allow_nan=False))
    else:
        unittest.main()
