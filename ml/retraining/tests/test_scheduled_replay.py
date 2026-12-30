"""Offline tests of the three scheduled cutoffs. No real replay, DAG, registry, or training."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from reco.replay_resume import boundary_context, canonical, request_id


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.first = datetime(2019, 11, 27, tzinfo=timezone.utc)
        self.boundary = "2019-12-01T00:00:00Z"
        self.run = "new-replay"
        self.clock = {"status": "replaying", "replay_run_id": self.run, "replay_time_utc": self.boundary}
        self.schedule = SimpleNamespace(first=self.first, run=self.run, interval=timedelta(hours=6),
                                        clock=lambda _: self.clock)
        self.cutoffs = [f"2019-11-27T{h:02d}:00:00Z" for h in (0, 6, 12, 18)]
        self.context = boundary_context(self.run, self.boundary, "events", {"0": 300})
        self.field = self.context["boundary_id"]
        signal = dict(self.context, command="resume_at_boundary", schema_version=1,
                      request_id=request_id(self.field), issued_at_utc="2026-01-01T00:00:00Z")
        self.ack = dict(self.context, request_id=signal["request_id"], state="resumed", logical_resume_count=1,
                        signal_sha256=hashlib.sha256(canonical(signal).encode()).hexdigest())
        self.result = {"day": "2019-11-30", "quality": "pass", "interest": "success", "fallback": "success",
                       "completion_sha256": "a" * 64, "quality_key": "approved"}
        self.daily = {self.field: {"signal": signal, "result": self.result}}
        self.prior = {}
        self.client = Mock()
        self.client.hgetall.side_effect = self.records
        self.client.hget.side_effect = lambda k, f: json.dumps(self.ack) if f == self.field else None

    def records(self, key):
        source = {f"rec:replay:daily_results:{self.run}": self.daily, f"rec:replay:training:{self.run}": self.prior}
        return {k: canonical(v) for k, v in source[key].items()}

    def due(self, i):
        from ml.retraining.scheduled_replay import due_cutoff
        return due_cutoff(self.client, self.schedule, self.cutoffs[i])

    def complete(self, index):
        self.prior[self.cutoffs[index]] = dict(run_id=f"train-{index}", confirmed=True, sha256="b"*64)

    def test_wait_for_boundary_and_actual_day_close(self):
        self.clock["replay_time_utc"] = "2019-11-30T23:59:59Z"
        self.assertFalse(self.due(0))
        self.clock["replay_time_utc"] = self.boundary
        self.daily.clear()
        self.assertFalse(self.due(0))

    def test_wait_when_not_replaying(self):
        self.clock["status"] = "waiting_daily_batch"
        self.assertFalse(self.due(0))

    def test_bad_quality_or_wrong_ack(self):
        self.result["quality"] = "failed"
        with self.assertRaises(ValueError):
            self.due(0)
        self.result["quality"] = "pass"
        self.ack["replay_run_id"] = "another"
        with self.assertRaises(ValueError):
            self.due(0)

    def test_wrong_run(self):
        self.clock["replay_run_id"] = "stale"
        self.assertFalse(self.due(0))

    def test_sequence(self):
        for index in range(3):
            self.assertEqual([self.due(i) for i in range(4)], [i == index for i in range(4)])
            self.complete(index)
        self.assertFalse(any(self.due(i) for i in range(4)))

    def test_unconfirmed_not_complete(self):
        self.complete(0)
        self.prior[self.cutoffs[0]]["confirmed"] = False
        self.assertFalse(self.due(1))
        self.assertFalse(self.due(0))

    def test_windows(self):
        from ml.retraining.scheduled_replay import windows
        for i in range(3):
            periods = windows(self.cutoffs[i])
            start = self.cutoffs[i + 1]
            self.assertEqual(periods["conversion_model"], [start, start.replace("11-27", "11-30")])
            end = (self.first + timedelta(hours=i * 6 + 24)).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.assertEqual(periods["rec_model"], [start, end])

    def test_only_read_live_versions_when_due(self):
        from ml.retraining.scheduled_replay import generate_demo_incoming
        plans = Mock()
        with patch("ml.retraining.scheduled_replay.read_live") as live:
            self.assertIsNone(generate_demo_incoming(self.client, self.schedule, self.cutoffs[1], None, plans))
        live.assert_not_called()
        plans.assert_not_called()

    def test_stale_model_prevents_write(self):
        from ml.retraining.scheduled_replay import bind_plan
        with self.assertRaisesRegex(ValueError, "version"):
            bind_plan({"conversion_model": {"current_version": "old"}, "rec_model": {}},
                      self.cutoffs[0], None, {"conversion_model": {"version": "new"}})

    def test_reject_stale_purchase_window(self):
        from ml.retraining.scheduled_replay import bind_plan
        live = {"conversion_model": {"version": "v1"}}
        plan = {"conversion_model": {"evaluation_period_utc": self.cutoffs[:2]}}
        with self.assertRaisesRegex(ValueError, "period"):
            bind_plan(plan, self.cutoffs[0], None, live)

    def test_three_cutoffs_resolve_fresh_service_state(self):
        from ml.retraining import scheduled_replay as gate
        import os

        with patch.dict(os.environ, MODEL_BUCKET="fixture"), patch.object(gate, "_validated_pair") as validate, \
                patch.object(gate, "_publish") as publish, patch.object(gate, "read_live") as reader, \
                patch("ml.retraining.service_validation.ServiceValidation") as service:
            for i in range(3):
                generation = min(i, 1)
                baseline = {"version": f"purchase-{generation}", "calibration": None,
                            "model_sha256": "a"*64, "bundle_sha256": "c"*64}
                rec = {"version": f"rec-{i}", "retriever_version": f"rel-{i}",
                       "ranker_sha256": "b"*64, "bundle_sha256": "d"*64}
                reader.side_effect = [baseline, rec, baseline, rec]
                service.return_value.runtime.side_effect = [baseline, rec]
                plans = Mock(return_value={"conversion_model": {"evaluation_snapshot": {}}, "rec_model": {}})
                sources = {
                    "conversion_model": {"baseline_models": {"current": {}}, "service_validation": {},
                                         "baseline_sha256": {"current": {"model": "a"*64}}},
                    "rec_model": {"current_bundle": {"ranker": {"sha256": "b"*64},
                                                      "retriever_version": f"rel-{i}"},
                                  "relations": {f"rel-{i}": {}}, "service_validation": {}},
                }
                validate.return_value = ("fixture", {}, sources)
                gate.generate_demo_incoming(self.client, self.schedule, self.cutoffs[i], None, plans)
                plan = validate.call_args.args[2]
                self.assertEqual(plan["conversion_model"]["current_version"], baseline["version"])
                self.assertEqual(plan["rec_model"]["current_version"], rec["version"])
                self.assertEqual(plan["previous_cutoff_utc"], self.cutoffs[i-1] if i else None)
                self.assertEqual(publish.call_count, i + 1)
                self.complete(i)
            self.prior.pop(self.cutoffs[2])
            reader.side_effect = [baseline, rec, baseline, dict(rec, version="changed")]
            service.return_value.runtime.side_effect = [baseline, rec]
            with self.assertRaisesRegex(ValueError, "changed"):
                gate.generate_demo_incoming(self.client, self.schedule, self.cutoffs[2], None, plans)
            self.assertEqual(publish.call_count, 3)

    def test_published_baseline_matches_real_api_contract(self):
        import os
        from ml.retraining.scheduled_replay import read_live
        from ml.retraining.tests.test_cutoff_claims import ConditionalObjects
        objects = ConditionalObjects()
        raw = canonical({"model_json": "test-model", "calibration": None}).encode()
        key = ("test", "models/conversion_model/current.json")
        pointer = {"conversion_model_version": "v1", "bundle_sha256": hashlib.sha256(raw).hexdigest(),
                   "bundle_key": "bundle"}
        objects.objects[key] = canonical(pointer).encode()
        objects.objects["test", "bundle"] = raw
        with patch.dict(os.environ, MODEL_BUCKET="test", MODEL_PREFIX="models", MODEL_VERSION_API="http://test"), \
                patch("ml.retraining.service_validation.api_metadata", return_value=pointer) as api:
            live = read_live(objects, "conversion_model")
            self.assertEqual(live["model_sha256"], hashlib.sha256(b"test-model").hexdigest())
            api.return_value = dict(pointer, conversion_model_version="v2")
            with self.assertRaisesRegex(ValueError, "published version"):
                read_live(objects, "conversion_model")
            objects.objects["test", "bundle"] = b"changed"
            with self.assertRaisesRegex(ValueError, "bundle"):
                read_live(objects, "conversion_model")

    def test_stale_ranker_and_relation(self):
        from ml.retraining.scheduled_replay import _baseline
        sources = {"conversion_model": {"baseline_models": {"current": {}},
                                        "baseline_sha256": {"current": {"model": "a"}}},
                   "rec_model": {"current_bundle": {"retriever_version": "rel", "ranker": {"sha256": "b"}},
                                 "relations": {"rel": {}}}}
        live = {"conversion_model": {"calibration": None, "model_sha256": "a"},
                "rec_model": {"retriever_version": "other", "ranker_sha256": "b"}}
        with self.assertRaisesRegex(ValueError, "relation"):
            _baseline(sources, live)
        live["rec_model"] = {"retriever_version": "rel", "ranker_sha256": "other"}
        with self.assertRaisesRegex(ValueError, "ranker"):
            _baseline(sources, live)
        live["conversion_model"]["model_sha256"] = "changed"
        with self.assertRaisesRegex(ValueError, "Purchase"):
            _baseline(sources, live)
