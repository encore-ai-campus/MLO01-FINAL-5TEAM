"""File adapter tests: real ML reconstruction/CF/ranker, synthetic frozen exports."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from ml.retraining.recommendation_inputs import FrozenRecommendationInputs, create_inputs
from ml.retraining.recommendation_stages import RecommendationStages, file_sha, reconstructed_query, write_json
from ml.retraining.steps import load_targets, recommendation_decision
from ml.retraining.tests.test_recommendation_stages import FixtureQueries
from ml.retraining.tests.test_steps import request, selection


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


class FrozenInputTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.root / "출력 폴더"
        self.context = request("rec_model")
        self.fixture = FixtureQueries("dev")
        self.events, self.requests = [], []
        self.sample = sorted([str(i) for i in range(1, 61)] + ["99"])
        user_sha = sha256(("\n".join(self.sample) + "\n").encode()).hexdigest()
        (self.root / "users.txt").write_text("\n".join(self.sample) + "\n", encoding="utf-8")
        write_json(self.root / "sample.json", {"version": self.context["sample_version"], "tiers": [{
            "basis_points": 200, "users_file": "users.txt", "users": len(self.sample), "user_list_sha256": user_sha}]})
        for i, item in enumerate((10, 20, 30, 40)):
            self.events.append(self.event(f"seed-{i}", 99, item, "view", self.fixture.split - 1000 + i))
        for user in range(1, 57):
            split = "training" if user <= 40 else "validation" if user <= 52 else "evaluation"
            base = self.fixture.split - 500 if user <= 40 else self.fixture.split if user <= 52 else self.fixture.cutoff
            ts = base + user * 3
            event = self.event(f"cart-{user}", user, 10, "cart", ts)
            event["price"] = 0.0
            self.events.append(event)
            self.requests.append({"request_id": f"request-{user}", "event_id": event["event_id"],
                "session_id": event["session_id"], "user_id": str(user), "split": split,
                "visible_event_count": len(self.events), "read_at_utc": iso(ts),
                "truth_final_at_utc": iso(ts + 2), "eligible_purchase_ids": ["20"],
                "last_raw_session_event_utc": iso(ts + 1), "browser_purchase_ids": [],
                "retriever_version": "historical"})
            self.events.append(self.event(f"buy-{user}", user, 20, "purchase", ts + 1))
        self.save_rows("events.jsonl", self.events)
        self.save_rows("requests.jsonl", self.requests)
        write_json(self.root / "historical.json", {"10": [[30, .9], [20, .6]]})
        selected = {**selection(self.context), "sample_user_list_sha256": user_sha,
                    "last_training_event_utc": self.requests[39]["last_raw_session_event_utc"]}
        self.spec = {"binding": {k: self.context[k] for k in
            ("snapshot_id", "delta_versions", "sample_version", "cutoff_utc", "current_version")},
            "selection": selected, "sample_manifest": self.artifact("sample.json"),
            "events": self.artifact("events.jsonl"), "requests": self.artifact("requests.jsonl"),
            "publication": {"deploy_version": "rec-2026.12.01-1", "feature_version": "synthetic-feature",
                            "policy": self.fixture.cfg},
            "interest_batches": [], "validation_start_utc": iso(self.fixture.split),
            "evaluation_period_utc": self.fixture.evaluation_period(self.context),
            "relations": {"historical": {"neighbors": self.artifact("historical.json"),
                "ready_at_utc": iso(self.fixture.split - 2000), "data_cutoff_utc": iso(self.fixture.split - 2001)}},
            "candidate_relation_ready_at_utc": iso(self.fixture.cutoff + 1),
            "current_bundle": {"version": self.context["current_version"], "mode": "rules",
                               "retriever_version": "historical", "ready_at_utc": iso(self.fixture.cutoff - 1)}}
        self.inputs = self.refresh()

    def event(self, event_id, user, item, action, ts):
        return {"event_id": event_id, "source_file": "fixture.parquet", "source_row": len(self.events),
                "event_time_utc": iso(ts), "user_id": str(user), "product_id": str(item), "event_type": action,
                "session_id": f"team-session-{user}", "raw_session_id": f"raw-browser-{user}",
                "category_code": None, "category_id": None, "brand": None, "price": float(item)}

    def save_rows(self, name, rows):
        (self.root / name).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def artifact(self, name):
        return {"path": name, "sha256": file_sha(self.root / name)}

    def refresh(self):
        for key in ("events", "requests"):
            self.spec[key] = self.artifact(self.spec[key]["path"])
        write_json(self.root / "input.json", self.spec)
        return FrozenRecommendationInputs(self.root / "input.json", file_sha(self.root / "input.json"), self.output)

    def interest_query(self, batches, read_at):
        from ml.retraining.request_replay import EventHistory
        self.spec["interest_batches"] = batches
        self.events = [
            self.event("before", 1, 20, "cart", self.start - 5),
            self.event("purchase", 1, 40, "purchase", self.start - 4),
            self.event("after", 1, 30, "view", self.start + 30),
            self.event("home", 1, 10, "view", read_at),
        ]
        for i, event in enumerate(self.events):
            event.update(session_id="old" if i < 2 else event["event_id"], source_row=i)
        self.save_rows("events.jsonl", self.events)
        provider = self.refresh()
        req = dict(self.requests[0], event_id="home", session_id="home", visible_event_count=4,
                   read_at_utc=iso(read_at), truth_final_at_utc=iso(read_at + 2000))
        history = EventHistory(provider.event_rows(self.context))
        return provider.query(req, history, "historical", self.context)

    def test_seed_boundary_only_limits_daily_interest(self):
        self.start = (self.fixture.split // 86400 + 1) * 86400
        daily = self.start + 86400
        batches = [{"cutoff_utc": iso(self.start), "available_at_utc": iso(self.start), "seed_input": True},
                   {"cutoff_utc": iso(daily), "available_at_utc": iso(daily + 1)}]
        before = self.interest_query(batches, daily + 1)
        after = self.interest_query(batches, daily + 2)
        for query, size in ((before, 3), (after, 2)):
            self.assertIn(40, query["excluded"])
            self.assertIn(20, query["items"])
            self.assertTrue(np.allclose(query["features"][:, query["feature_names"].index("history_size_log")],
                                        np.log1p(size)))
            reconstructed_query(query, "dev")
        del batches[0]["seed_input"]
        legacy = self.interest_query(batches, daily + 2)
        self.assertFalse(np.array_equal(legacy["features"], after["features"]))

    def test_fractional_publication_time_is_not_an_event_timestamp(self):
        self.start = (self.fixture.split // 86400 + 1) * 86400
        daily = self.start + 86400
        batches = [{"cutoff_utc": iso(self.start), "available_at_utc": iso(self.start), "seed_input": True},
                   {"cutoff_utc": iso(daily), "available_at_utc": iso(daily + 0.716308)}]
        before = self.interest_query(batches, daily)
        after = self.interest_query(batches, daily + 1)
        self.assertEqual(after["team_input"]["interest_batches"][1].available_at, daily + 0.716308)
        for query, size in ((before, 3), (after, 2)):
            self.assertTrue(np.allclose(query["features"][:, query["feature_names"].index("history_size_log")],
                                        np.log1p(size)))
        with self.assertRaises(ValueError):
            self.interest_query([dict(batches[1], cutoff_utc=iso(daily)[:19] + ".0000001Z")], daily + 1)
        for value in [iso(daily)[:19], iso(daily - 1), iso(daily)[:19] + ".1234567Z"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.interest_query([dict(batches[1], available_at_utc=value)], daily + 1)

    def test_unconfirmed_batch_is_not_an_empty_list(self):
        from ml.retraining.recommendation_inputs import interest_batches
        self.assertEqual(interest_batches([]), [])
        cutoff = iso((self.fixture.split // 86400 + 1) * 86400)
        for rows in ({}, "", None, [None], [{}], [{"cutoff_utc": cutoff}],
                     [{"cutoff_utc": cutoff, "available_at_utc": None}]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                interest_batches(rows)

    def test_relation_requires_an_explicit_exact_ready_time(self):
        row = self.requests[0]
        events = self.inputs.event_rows(self.context)
        relation = self.spec["relations"]["historical"]
        prior = relation.pop("ready_at_utc")
        for value in ("missing", None, prior[:19] + ".0000001Z", row["read_at_utc"]):
            if value != "missing":
                relation["ready_at_utc"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.refresh().query(row, events, "historical", self.context)
        relation["ready_at_utc"] = prior
        self.refresh().query(row, events, "historical", self.context)

    def test_ambiguous_seed_is_rejected(self):
        self.start = (self.fixture.split // 86400 + 1) * 86400
        seed = {"cutoff_utc": iso(self.start), "available_at_utc": iso(self.start), "seed_input": True}
        daily = {"cutoff_utc": iso(self.start + 86400), "available_at_utc": iso(self.start + 86400)}
        for batches in [[seed, seed], [dict(seed, seed_input="true")], [seed, dict(daily, seed_input=True)],
                        [dict(seed, seed_input=False), dict(daily, seed_input=True)]]:
            with self.subTest(batches=batches), self.assertRaises(ValueError):
                self.interest_query(batches, self.start + 86402)

    def train(self):
        selected = self.inputs.training_input(self.context)
        root = self.output / self.context["run_id"] / "rec_model"
        export = self.inputs.build_relations(self.context, selected, root / "relations")
        relation = json.loads((export / "manifest.json").read_bytes())["retriever_version"]
        stages = RecommendationStages(root, self.inputs, repeats=20)
        candidate = stages.train(self.context, selected, relation)
        return stages, candidate, export

    def test_frozen_exports_through_cf_real_ranker_reload_and_three_comparisons(self):
        stages, candidate, export = self.train()
        training = json.loads((stages.directory / "candidate/training.json").read_bytes())
        self.assertEqual(training["code_version"], self.context["code_version"])
        self.assertEqual(training["train_cutoff_time_utc"], self.requests[39]["last_raw_session_event_utc"])
        self.assertEqual(training["fit"]["groups"], 40)
        self.assertGreater(training["probe_distinct_scores"], 1)
        self.assertFalse(list(self.output.rglob("*.sqlite")))
        manifest = json.loads((export / "manifest.json").read_bytes())
        generation = json.loads((export / "export_report.json").read_bytes())
        self.assertLess(generation["support"]["newest_event_ts"], self.fixture.cutoff)
        self.assertEqual(manifest["checksums"]["item_neighbors.csv"], file_sha(export / "item_neighbors.csv"))
        with patch("reco.cf.fit", side_effect=AssertionError("unexpected refit")):
            self.assertEqual(self.train()[1], candidate)
        report = stages.compare(self.context, candidate)
        self.assertEqual(report["bundle"]["ndcg"]["requests_with_truth"], 4)
        self.assertEqual(len({report[k]["population_sha256"] for k in ("relation", "ranking", "bundle")}), 1)
        self.assertEqual(recommendation_decision(report, load_targets()), "defer")
        self.assertEqual(stages.compare(self.context, candidate), report)

    def test_request_id_event_id_and_canonical_session_are_separate(self):
        selected = self.inputs.training_input(self.context)
        rows, _, _ = self.inputs.fit_queries(self.context, selected)
        q = rows[0]
        self.assertEqual(q["request_id"], "request-1")
        self.assertEqual(q["event_id"], "cart-1")
        self.assertEqual(q["session_id"], "team-session-1")
        self.assertEqual(q["team_input"]["rows"][-1][0].raw_session, "raw-browser-1")
        np.testing.assert_array_equal(reconstructed_query(q, "dev")["features"], q["features"])
        feature = q["features"][q["items"].index(10), q["feature_names"].index("price_missing")]
        self.assertEqual(feature, 1.)

    def test_prepare_rejects_last_action_from_a_group_without_purchase_targets(self):
        self.requests[39]["eligible_purchase_ids"] = []
        self.save_rows("requests.jsonl", self.requests)
        source = self.refresh()
        with patch("reco.cf.fit") as cf_fit, patch("lightgbm.train") as ranker_fit:
            with self.assertRaisesRegex(ValueError, "differs from actual.*reported=.*actual="):
                source.training_input(self.context)
        cf_fit.assert_not_called()
        ranker_fit.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_prepare_ignores_all_positive_and_no_hit_groups_when_matching_training_time(self):
        q = self.inputs.query(self.requests[39], self.inputs.history(self.context), "historical", self.context)
        for targets in ([], ["99999999"], [str(item) for item in q["items"]]):
            with self.subTest(targets=targets):
                self.requests[39]["eligible_purchase_ids"] = targets
                self.save_rows("requests.jsonl", self.requests)
                self.spec["selection"]["last_training_event_utc"] = self.requests[38]["last_raw_session_event_utc"]
                source = self.refresh()
                selected = source.training_input(self.context)
                self.assertEqual(selected["last_training_event_utc"], self.requests[38]["last_raw_session_event_utc"])
        self.assertFalse(self.output.exists())

    def test_prepare_requires_rankable_groups_in_training_and_validation(self):
        for stage in ("training", "validation"):
            with self.subTest(stage=stage):
                rows = [{**row, "eligible_purchase_ids": []} if row["split"] == stage else row
                        for row in self.requests]
                self.save_rows("requests.jsonl", rows)
                with self.assertRaisesRegex(ValueError, "No rankable groups in " + stage):
                    self.refresh().training_input(self.context)
        self.assertFalse(self.output.exists())

    def test_prepare_and_train_report_the_same_action_time_after_skipping_last_group(self):
        self.requests[39]["eligible_purchase_ids"] = []
        self.save_rows("requests.jsonl", self.requests)
        self.spec["selection"]["last_training_event_utc"] = self.requests[38]["last_raw_session_event_utc"]
        self.inputs = self.refresh()
        selected = self.inputs.training_input(self.context)
        stages, _, _ = self.train()
        record = json.loads((stages.directory / "candidate/training.json").read_bytes())
        self.assertEqual(record["train_cutoff_time_utc"], selected["last_training_event_utc"])
        self.assertEqual(record["input_timing"]["training"]["last_raw_event_request_id"], "request-39")

    def test_prepare_rejects_label_at_split_and_raw_action_outside_label_bounds(self):
        original = dict(self.requests[39])
        after_label = iso(datetime.fromisoformat(original["truth_final_at_utc"]).timestamp() + 1)
        for changes, message in (({"truth_final_at_utc": iso(self.fixture.split)}, "unavailable training truth"),
                                 ({"last_raw_session_event_utc": after_label}, "outside request/label")):
            with self.subTest(changes=changes):
                self.requests[39] = {**original, **changes}
                self.save_rows("requests.jsonl", self.requests)
                with self.assertRaisesRegex(ValueError, message):
                    self.refresh().training_input(self.context)

    def test_prepare_rechecks_input_bytes_after_success(self):
        self.inputs.training_input(self.context)
        with (self.root / "requests.jsonl").open("a", encoding="utf-8") as stream:
            stream.write("{}\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.inputs.training_input(self.context)

    def test_spark_parquet_utc_events_and_requests_match_jsonl_candidates_and_features(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        baseline = self.inputs.fit_queries(self.context, self.inputs.training_input(self.context))
        for key, rows in (("events", self.events), ("requests", self.requests)):
            converted = [{name: datetime.fromisoformat(value).replace(tzinfo=None)
                          if name.endswith("_utc") and isinstance(value, str) else value
                          for name, value in row.items()} for row in rows]
            table = pa.Table.from_pylist(converted)
            for index, field in enumerate(table.schema):
                if field.name.endswith("_utc") and pa.types.is_timestamp(field.type):
                    table = table.set_column(index, field.name, table[field.name].cast(pa.timestamp("ns")))
            name = key + ".parquet"
            pq.write_table(table, self.root / name)
            self.spec[key] = self.artifact(name)
        source = self.refresh()
        self.assertEqual(list(source.records(self.spec["events"])), self.events)
        self.assertEqual(source.requests(), self.requests)
        actual = source.fit_queries(self.context, source.training_input(self.context))
        for expected_rows, actual_rows in zip(baseline[:2], actual[:2]):
            self.assertEqual(len(expected_rows), len(actual_rows))
            for expected, received in zip(expected_rows, actual_rows):
                self.assertEqual(expected["items"], received["items"])
                self.assertEqual(expected["sources"], received["sources"])
                np.testing.assert_array_equal(expected["features"], received["features"])
                np.testing.assert_array_equal(expected["extra_features"], received["extra_features"])

    def test_parquet_utc_rejects_non_utc_and_nanoseconds_without_rounding(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        for kind, value, expected in ((pa.timestamp("ns", tz="Asia/Seoul"), 1574000000000000000, "UTC Parquet"),
                                      (pa.timestamp("ns"), 1574000000000000001, "nanosecond")):
            with self.subTest(kind=kind):
                pq.write_table(pa.table({"event_time_utc": pa.array([value], type=kind)}), self.root / "bad.parquet")
                with self.assertRaisesRegex(ValueError, expected):
                    list(self.inputs.records(self.artifact("bad.parquet")))

    def test_parquet_utc_tick_units_nulls_lists_and_large_ids_are_exact(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        for unit, scale in (("s", 1), ("ms", 1000), ("us", 1000000), ("ns", 1000000000)):
            for zone in (None, "UTC", "Etc/UTC"):
                with self.subTest(unit=unit, zone=zone):
                    ticks = [-scale, 0, 1574000000 * scale, None]
                    table = pa.table({
                        "event_time_utc": pa.array(ticks, type=pa.timestamp(unit, tz=zone)),
                        "source_row": pa.array([2**62 + 1, 0, 1, 2], type=pa.int64()),
                        "eligible_purchase_ids": [["10", "20"], [], None, ["30"]],
                        "price": [0., None, 12.5, 1.],
                    })
                    pq.write_table(table, self.root / "ticks.parquet")
                    rows = list(self.inputs.records(self.artifact("ticks.parquet")))
                    self.assertEqual([r["event_time_utc"] for r in rows],
                        [(epoch - timedelta(seconds=1)).isoformat(), epoch.isoformat(),
                         datetime.fromtimestamp(1574000000, timezone.utc).isoformat(), None])
                    self.assertEqual(rows[0]["source_row"], 2**62 + 1)
                    self.assertIs(type(rows[0]["source_row"]), int)
                    self.assertEqual([r["eligible_purchase_ids"] for r in rows],
                                     [["10", "20"], [], None, ["30"]])
                    self.assertEqual([r["price"] for r in rows], [0., None, 12.5, 1.])

    def test_parquet_utc_microseconds_preserved_and_negative_nanoseconds_rejected(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        expected = datetime(2019, 11, 17, 12, 34, 56, 123456, tzinfo=timezone.utc)
        for unit in ("us", "ns"):
            with self.subTest(unit=unit):
                table = pa.table({"read_at_utc": pa.array([expected], type=pa.timestamp(unit, tz="UTC"))})
                pq.write_table(table, self.root / "microseconds.parquet")
                row, = self.inputs.records(self.artifact("microseconds.parquet"))
                self.assertEqual(row["read_at_utc"], expected.isoformat())
        pq.write_table(pa.table({"read_at_utc": pa.array([-1], type=pa.timestamp("ns", tz="UTC"))}),
                       self.root / "negative-ns.parquet")
        with self.assertRaisesRegex(ValueError, "nanosecond"):
            list(self.inputs.records(self.artifact("negative-ns.parquet")))

    def test_parquet_does_not_invent_timezone_for_other_fields_or_relax_jsonl(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        from ml.retraining.recommendation_inputs import instant
        value = datetime(2019, 11, 17, 12)
        pq.write_table(pa.table({"event_time": [value], "event_time_utc": pa.array([None], type=pa.timestamp("ns"))}),
                       self.root / "other.parquet")
        row, = list(self.inputs.records(self.artifact("other.parquet")))
        self.assertEqual(row["event_time"], value)
        self.assertIsNone(row["event_time_utc"])
        for unqualified in (value, value.isoformat()):
            with self.assertRaisesRegex(ValueError, "explicit UTC"):
                instant(unqualified)

    def test_snapshot_sample_and_artifact_mutation_fail(self):
        for key, value in (("snapshot_id", "other"), ("delta_versions", {"silver_behavior": 42}),
                           ("sample_version", "other")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "another"):
                self.inputs.training_input({**self.context, key: value})
        (self.root / "users.txt").write_text("1\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.inputs.training_input(self.context)
        with (self.root / "events.jsonl").open("a") as out:
            out.write("{}\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            list(self.inputs.records(self.spec["events"]))

    def test_missing_session_and_label_evidence_are_not_fabricated(self):
        del self.events[0]["session_id"]
        self.save_rows("events.jsonl", self.events)
        source = self.refresh()
        with self.assertRaisesRegex(ValueError, "Missing team event fields"):
            source.event_rows(self.context)
        del self.requests[0]["truth_final_at_utc"]
        self.save_rows("requests.jsonl", self.requests)
        source = self.refresh()
        with self.assertRaisesRegex(ValueError, "Missing ML request evidence"):
            source.requests()

    def test_duplicate_request_and_event_or_outside_sample_stop(self):
        self.requests[1]["request_id"] = self.requests[0]["request_id"]
        self.save_rows("requests.jsonl", self.requests)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.refresh().requests()
        for fault in ("duplicate", "sample"):
            row = dict(self.events[0])
            row["event_id"] = self.events[1]["event_id"] if fault == "duplicate" else "other"
            row["user_id"] = "999" if fault == "sample" else row["user_id"]
            self.save_rows("events.jsonl", [row, *self.events[1:]])
            with self.subTest(fault=fault), self.assertRaisesRegex(ValueError, "Duplicate/invalid"):
                self.refresh().event_rows(self.context)

    def test_future_prefix_and_relation_ready_boundary_stop(self):
        events = self.inputs.event_rows(self.context)
        row = dict(self.requests[0])
        row["visible_event_count"] += 1
        with self.assertRaisesRegex(ValueError, "future event"):
            self.inputs.query(row, events, "historical", self.context)
        self.spec["relations"]["historical"]["ready_at_utc"] = self.requests[0]["read_at_utc"]
        with self.assertRaisesRegex(ValueError, "available before"):
            self.refresh().query(self.requests[0], events, "historical", self.context)

    def test_label_at_training_split_is_rejected(self):
        self.requests[0]["truth_final_at_utc"] = iso(self.fixture.split)
        self.save_rows("requests.jsonl", self.requests)
        self.inputs = self.refresh()
        with self.assertRaisesRegex(ValueError, "unavailable training truth"):
            self.train()

    def test_request_truth_must_be_a_distinct_list(self):
        for value in ("20", ["20", "20"]):
            self.requests[0]["eligible_purchase_ids"] = value
            self.save_rows("requests.jsonl", self.requests)
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "distinct product ID list"):
                self.refresh().requests()

    def test_purchase_home_prefix_excludes_every_current_session_purchase(self):
        events = self.inputs.event_rows(self.context)
        row = dict(self.requests[0])
        row.update(event_id="buy-1", visible_event_count=row["visible_event_count"] + 1,
                   read_at_utc=iso(events[row["visible_event_count"]][0].ts))
        q = self.inputs.query(row, events, "historical", self.context)
        self.assertNotIn(20, q["items"])
        self.assertEqual(reconstructed_query(q, "dev")["items"], q["items"])

    def test_parquet_events_and_factory_produce_same_inputs(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        expected = self.inputs.event_rows(self.context)
        pq.write_table(pa.Table.from_pylist(self.events), self.root / "events.parquet")
        self.spec["events"] = self.artifact("events.parquet")
        self.inputs = self.refresh()
        with patch.dict(os.environ, {"ML_RECOMMENDATION_INPUT_MANIFEST": str(self.root / "input.json"),
            "ML_RECOMMENDATION_INPUT_SHA256": file_sha(self.root / "input.json"),
            "ML_RETRAINING_OUTPUT_ROOT": str(self.output)}):
            self.assertEqual(create_inputs().event_rows(self.context), expected)

    def test_service_result_missing_does_not_pass_and_wrong_run_fails(self):
        self.assertIsNone(self.inputs.live_feature_version(self.context))
        self.assertFalse(self.inputs.serving_validation_passed(self.context, "new", {}))
        self.spec["serving_check_path"] = "serving.json"
        self.inputs = self.refresh()
        write_json(self.root / "serving.json", {"run_id": "wrong"})
        with self.assertRaisesRegex(ValueError, "another run"):
            self.inputs.live_feature_version(self.context)

    def test_relation_retry_recovers_bundle_and_detects_changed_report(self):
        selected = self.inputs.training_input(self.context)
        output = self.output / self.context["run_id"] / "rec_model" / "relations"
        bundle = self.inputs.build_relations(self.context, selected, output)
        (output / "result.json").unlink()  # Simulate stop between bundle and marker publication.
        self.assertEqual(self.inputs.build_relations(self.context, selected, output), bundle)
        report = json.loads((bundle / "export_report.json").read_bytes())
        report["support"]["newest_event_ts"] -= 1
        write_json(bundle / "export_report.json", report)
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.inputs.build_relations(self.context, selected, output)

    def test_service_check_must_match_run_model_relation_and_timestamp(self):
        self.spec["serving_check_path"] = "serving.json"
        source = self.refresh()
        evidence = {"run_id": self.context["run_id"], "rec_model_version": "candidate",
                    "retriever_version": "cf-new", "live_feature_version": "v1", "status": "pass",
                    "checked_at_utc": "2026-12-01T00:00:00Z"}
        write_json(self.root / "serving.json", evidence)
        self.assertEqual(source.live_feature_version(self.context), "v1")
        self.assertTrue(source.serving_validation_passed(self.context, "candidate", {"retriever_version": "cf-new"}))
        self.assertFalse(source.serving_validation_passed(self.context, "candidate", {"retriever_version": "cf-old"}))
        self.assertFalse(source.serving_validation_passed(self.context, "other", {"retriever_version": "cf-new"}))
        del evidence["checked_at_utc"]
        write_json(self.root / "serving.json", evidence)
        self.assertFalse(source.serving_validation_passed(self.context, "candidate", {"retriever_version": "cf-new"}))

    def test_configured_worker_uses_file_adapter_with_existing_db_loader_boundary(self):
        from ml.retraining.recommendation_worker import create_worker
        def ready(connection, bundle):
            from ml.rec_model.relation_provenance import read_generation_report, relation_times
            manifest = json.loads((bundle / "manifest.json").read_bytes())
            generation = read_generation_report(bundle)
            cutoff, last = relation_times(manifest, generation)
            return {"state": "ready", "retriever_version": manifest["retriever_version"],
                "relation_rows": generation["support"]["relations"], "json_batch_matches": True,
                "relation_csv_sha256": manifest["checksums"]["item_neighbors.csv"],
                "source_json_sha256": manifest["checksums"]["neighbors.json"],
                "data_cutoff_at": cutoff.isoformat(), "train_cutoff_at": last.isoformat()}
        with patch.dict(os.environ, {"ML_RECOMMENDATION_INPUT_FACTORY": "ml.retraining.recommendation_inputs:create_inputs",
            "ML_RECOMMENDATION_INPUT_MANIFEST": str(self.root / "input.json"),
            "ML_RECOMMENDATION_INPUT_SHA256": file_sha(self.root / "input.json"),
            "ML_RETRAINING_OUTPUT_ROOT": str(self.output), "REC_POSTGRES_DSN": "mocked"}), \
                patch("psycopg.connect"), \
                patch("ml.rec_model.load_postgres_relations.load_relations", side_effect=ready) as loader:
            worker = create_worker()
            self.assertFalse(self.output.exists())
            context = {**self.context, "targets": load_targets()}
            selected = worker.training_input(context)
            relation = worker.build_relations(context, selected)
            candidate = worker.train(context, selected, relation)
            self.assertEqual(candidate, self.spec["publication"]["deploy_version"])
            self.assertEqual(worker.compare(context, candidate)["bundle"]["ndcg"]["requests"], 4)
            self.assertFalse(worker.serving_validation_passed(context, candidate))
            loader.assert_called_once()

    def test_shared_prefixes_keep_export_order_and_reuse_relations(self):
        from ml.retraining.request_replay import EventPrefix, RequestReplay
        self.requests.reverse()
        self.save_rows("requests.jsonl", self.requests)
        self.inputs = self.refresh()
        selected = self.inputs.training_input(self.context)
        observations = []
        original = RequestReplay.prepare
        def prepare(replay, *args, **kwargs):
            result = original(replay, *args, **kwargs)
            observations.append(replay.observed_events)
            return result
        with patch.object(RequestReplay, "prepare", prepare):
            training, validation, _ = self.inputs.fit_queries(self.context, selected)
        self.assertEqual([q["request_id"] for q in training],
                         [r["request_id"] for r in self.requests if r["split"] == "training"])
        queries = training + validation
        self.assertTrue(all(isinstance(q["team_input"]["rows"], EventPrefix) for q in queries))
        self.assertEqual(len({id(q["team_input"]["rows"].history) for q in queries}), 1)
        self.assertEqual(len({id(q["team_input"]["neighbors"]) for q in queries}), 1)
        self.assertEqual(max(observations), max(q["team_input"]["rows"].count for q in queries))

    def test_cached_inputs_are_checked_before_reuse_and_after_consumption(self):
        selected = self.inputs.training_input(self.context)
        self.inputs.fit_queries(self.context, selected)
        for name in ("events.jsonl", "historical.json", "input.json", "users.txt"):
            path = self.root / name
            content = path.read_bytes()
            path.write_bytes(content + b" ")
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.inputs.verify_inputs(self.context)
            path.write_bytes(content)
        self.inputs.verify_inputs(self.context)

    def test_cached_candidate_relation_still_checks_csv_and_retry_marker(self):
        selected = self.inputs.training_input(self.context)
        root = self.output / self.context["run_id"] / "rec_model" / "relations"
        bundle = self.inputs.build_relations(self.context, selected, root)
        version = json.loads((bundle / "manifest.json").read_bytes())["retriever_version"]
        self.inputs.relation(version, self.context)
        for path in (bundle / "item_neighbors.csv", root / "result.json"):
            content = path.read_bytes()
            path.write_bytes(content + b"corrupt")
            with self.subTest(name=path.name), self.assertRaisesRegex(ValueError, "checksum"):
                self.inputs.verify_inputs(self.context)
            path.write_bytes(content)

    def test_compact_and_legacy_reconstruction_fit_identical_saved_ranker(self):
        from ml.retraining.request_replay import reconstruct_many
        selected = self.inputs.training_input(self.context)
        training, validation, split = self.inputs.fit_queries(self.context, selected)
        def legacy(q):
            evidence = q["team_input"]
            return {**q, "team_input": {**evidence, "rows": list(evidence["rows"]),
                                        "neighbors": dict(evidence["neighbors"])}}
        legacy_training, legacy_validation = [legacy(q) for q in training], [legacy(q) for q in validation]
        compact = reconstruct_many(training + validation, "dev")
        old = reconstruct_many(legacy_training + legacy_validation, "dev")
        self.assertTrue(all(q["team_input_digest_version"] == "ml-event-prefix-v2" for q in compact))
        for left, right in zip(compact, old):
            self.assertEqual(left["items"], right["items"])
            self.assertEqual(left["sources"], right["sources"])
            np.testing.assert_array_equal(left["features"], right["features"])
            np.testing.assert_array_equal(left["extra_features"], right["extra_features"])
        root = self.output / "parity"
        first = RecommendationStages(root / "compact", self.inputs, repeats=20)
        first.train(self.context, selected, "candidate-relation")
        rows = [("training", i, q) for i, q in enumerate(legacy_training)]
        rows += [("validation", i, q) for i, q in enumerate(legacy_validation)]
        with patch.object(self.inputs, "stream_fit_queries", return_value=(split, rows)):
            second = RecommendationStages(root / "legacy", self.inputs, repeats=20)
            second.train(self.context, selected, "candidate-relation")
        self.assertEqual(file_sha(first.directory / "candidate/ranker.txt"),
                         file_sha(second.directory / "candidate/ranker.txt"))


if __name__ == "__main__":
    unittest.main()
