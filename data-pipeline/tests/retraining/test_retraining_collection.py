"""Isolated replay generator -> collector -> ML export contract."""

from pathlib import Path
import json
import unittest

from data06.collect_retraining import collect, START, line
from data06.prepare_retraining import MONTH_END, prepare
from data06.export_retraining import digest
from ml.retraining.replay_handoff import _TIMES
import test_retraining_sources as fixtures


class Collector(unittest.TestCase):
    def setUp(self):
        fixtures.SourceTests.setUp(self)
        self.out = self.root / "collected"
        self.config = self.root / "plan.json"
        self.plan = dict(
            request_mode="ordered_view_prefix",
            replay_run_id=self.run,
            start=START,
            tables={},
            audits={},
            delta_versions={"silver_behavior": 0, "bronze_feedback": 1},
            sample=str(self.src / "sample/manifest.json"),
            interest_batches=str(self.src / "interest_batches.json"),
        )
        for t in (*_TIMES, MONTH_END):
            uri = (
                "s3://example/" + t[11:13] + ".json"
                if t != MONTH_END
                else "s3://example/month.json"
            )
            row = json.loads(
                self.audits[uri]
                if t != MONTH_END
                else (self.src / "evaluation/quality-audit.json").read_bytes()
            )
            row["delta_versions"] = self.plan["delta_versions"]
            self.audits[uri] = fixtures.encode(row)
            self.plan["audits"][t] = dict(
                uri=uri, run_id=row["run_id"], snapshot_id=row["snapshot_id"], attempt=1
            )
        first = dict(
            self.events[0], event_id="first", session_id="first", event_time_utc=START
        )
        events = [first, *self.events]
        feedback = []
        for i, row in enumerate(events):
            row.update(
                product_id="123",
                category_code="cat",
                category_id="2",
                brand="brand",
                sequence=i,
                behavior_partition=0,
                behavior_offset=i,
                judge_result="passed",
            )
            if row["event_type"] == "view":
                feedback.append(
                    dict(
                        row,
                        log_type="prediction",
                        prediction_id="p" + str(i),
                        input_event_id=row["event_id"],
                    )
                )
        for name, rows in [("silver_behavior", events), ("bronze_feedback", feedback)]:
            path = self.root / (name + ".parquet")
            fixtures.write(path, rows)
            self.plan["tables"][name] = dict(
                parquet=str(path),
                sha256=digest(path),
                version=self.plan["delta_versions"][name],
            )
        for name, row in [
            (
                "summary",
                dict(
                    summary=dict(zero_failures=True),
                    reconciliation=dict(
                        reconciled=True, jsonl_line_count=5, personalized_records=5
                    ),
                ),
            ),
            (
                "completion",
                dict(
                    replay_run_id=self.run,
                    complete_before_utc=MONTH_END,
                    all_stages_drained=True,
                    delta_versions={"silver_behavior": 0},
                    source_end_offsets={"0": len(events)},
                ),
            ),
        ]:
            path = self.root / name
            path.write_text(line(row), encoding="utf8")
            self.plan[name] = str(path)
        resp = self.root / "responses"
        resp.write_text(
            "".join(
                line(
                    dict(
                        r,
                        record_type="replay_recommendation",
                        status="ok",
                        http_status=200,
                        is_fallback=False,
                        product_id="123",
                        occurred_at=r["read_at_utc"],
                    )
                )
                for r in self.requests
            ),
            encoding="utf8",
        )
        self.plan["responses"] = str(resp)

    def gather(self):
        self.config.write_text(line(self.plan), encoding="utf8")
        return collect(self.config, self.out, self.run, self.audits.__getitem__)

    def test_whole_chain(self):
        target = self.gather()
        self.assertEqual(target, self.gather())
        receipt = json.loads((target / "collection.json").read_bytes())
        self.assertEqual(receipt["requests"][_TIMES[-1]]["evaluation_with_purchase"], 1)
        self.assertEqual(receipt["requests"][_TIMES[0]]["evaluation_with_purchase"], 0)
        prepare(
            self.out,
            self.root / "prepared",
            self.root / "exports",
            self.run,
            self.audits.__getitem__,
        )
        self.assertTrue(
            (self.root / "exports" / self.run / "data.json.sha256").exists()
        )
        self.assertEqual(len((target / "requests.jsonl").read_text().splitlines()), 5)
        for h in ["00", "06", "12"]:
            records = (
                (target / h / "purchase/snapshot/observations.jsonl")
                .read_text()
                .splitlines()
            )
            self.assertTrue(
                all(
                    json.loads(r)["event_time_utc"] < "2019-11-27T" + h + ":00:00Z"
                    for r in records
                )
            )

    def test_partial_or_different_inputs(self):
        for key, value in [
            ("start", "2019-11-26T23:50:00Z"),
            ("replay_run_id", "foreign"),
        ]:
            with (
                self.subTest(key=key),
                unittest.mock.patch.dict(self.plan, {key: value}),
                self.assertRaises(ValueError),
            ):
                self.gather()
        self.plan["tables"]["bronze_feedback"]["version"] = 2
        with self.assertRaises(ValueError):
            self.gather()
        self.assertFalse((self.out / self.run).exists())

    def test_pinned_delta(self):
        try:
            from deltalake import write_deltalake
        except ImportError:
            self.skipTest("Run Delta integration in the collector image")
        import pyarrow.parquet as pq

        for name, ref in self.plan["tables"].items():
            uri = str(self.root / name)
            table = pq.read_table(ref["parquet"])
            write_deltalake(uri, table)
            if ref["version"] == 1:
                write_deltalake(uri, table, mode="overwrite")
            write_deltalake(uri, table.slice(0, 0), mode="overwrite")
            self.plan["tables"][name] = {"uri": uri, "version": ref["version"]}
        self.assertTrue((self.gather() / "evaluation/snapshot/truth.jsonl").exists())

    def test_incomplete_coverage(self):
        path = Path(self.plan["completion"])
        record = json.loads(path.read_bytes())
        record["source_end_offsets"]["0"] += 1
        path.write_text(line(record), encoding="utf8")
        with self.assertRaises(ValueError):
            self.gather()
        self.assertFalse((self.out / self.run).exists())

    def test_missing_requests(self):
        Path(self.plan["responses"]).write_text("", encoding="utf8")
        with self.assertRaises(ValueError):
            self.gather()
        self.assertFalse((self.out / self.run).exists())
