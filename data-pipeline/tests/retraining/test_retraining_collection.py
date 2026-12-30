"""Isolated replay generator -> collector -> ML export contract."""

from pathlib import Path
import json
import unittest

from data06.collect_retraining import collect, START, line
from data06.prepare_retraining import MONTH_END, prepare
from data06.export_retraining import digest, eligible_split
from ml.retraining.replay_handoff import _TIMES
from ml.retraining.scheduled_replay import windows
from ml.retraining.steps import utc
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
        events = [dict(first, event_type="cart"), *self.events]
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
                        input_time_utc=row["event_time_utc"],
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
        read = utc(self.requests[-1]["read_at_utc"])
        final = utc(self.sessions[-1]["confirmed_at_utc"])
        for cutoff in _TIMES:
            start, end = map(utc, windows(cutoff)["rec_model"])
            self.assertEqual(
                receipt["requests"][cutoff]["evaluation_with_purchase"],
                int(start <= read <= final < end),
                cutoff,
            )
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

    def auto_inputs(self):
        from data06.retraining_boundary import build_plan
        from shutil import copyfile

        root = self.src.parent
        env = {"REPLAY_GENERATOR_PERMILLE": "1000", "ML_QUALITY_BUCKET": "example"}
        for name, ref in self.plan["tables"].items():
            env[name.upper() + "_URI"] = ref.get("uri", name)
        for key in ("completion", "responses"):
            copyfile(
                self.plan[key],
                self.src / (key + (".json" if key == "completion" else ".jsonl")),
            )
        for cutoff, ref in self.plan["audits"].items():
            path = self.src / "incoming" / ref["run_id"] / "common-request.json"
            path.parent.mkdir(parents=True)
            path.write_text(
                line(
                    dict(
                        replay_run_id=self.run,
                        cutoff_utc=cutoff,
                        run_id=ref["run_id"],
                        snapshot_id=ref["snapshot_id"],
                        audit_attempt=1,
                        delta_versions=self.plan["delta_versions"],
                    )
                ),
                encoding="utf8",
            )
            self.audits[
                f"s3://example/quality/{ref['run_id']}/{ref['snapshot_id']}/1.json"
            ] = self.audits[ref["uri"]]
        Path(self.plan["summary"]).unlink()
        return env, lambda: build_plan(root, self.run, env, self.audits.__getitem__)

    def test_live_auto_plan(self):
        import pyarrow.parquet as pq

        try:
            from deltalake import write_deltalake
        except ImportError:
            self.skipTest("Run Delta integration in the collector image")

        for name, ref in self.plan["tables"].items():
            uri = str(self.root / name)
            table = pq.read_table(ref["parquet"])
            write_deltalake(uri, table)
            if ref["version"]:
                write_deltalake(uri, table, mode="overwrite")
            write_deltalake(uri, table.slice(0, 0), mode="overwrite")
            ref["uri"] = uri
        env, build = self.auto_inputs()
        log = self.src / "responses.jsonl"
        with log.open("ab") as writer:
            writer.write(
                line(dict(replay_run_id=self.run, occurred_at=MONTH_END)).encode()
                + b'{"unfinished":'
            )
            writer.flush()
            config = build()
            self.assertEqual(config, build())
            target = collect(config, self.out, self.run, self.audits.__getitem__)
            self.assertEqual(
                len((target / "requests.jsonl").read_text().splitlines()), 5
            )
            self.assertEqual(
                len((target / "month-responses.jsonl").read_text().splitlines()), 5
            )
            self.assertTrue((target / "evaluation/snapshot/truth.jsonl").exists())
            prepare(
                self.out,
                self.root / "work",
                self.root / "exports",
                self.run,
                self.audits.__getitem__,
            )
        env["REPLAY_GENERATOR_PERMILLE"] = "999"
        with self.assertRaises(FileExistsError):
            build()

    def test_live_missing_duplicate_failed(self):
        self.plan["permille"] = 1000
        path = Path(self.plan["responses"])
        lines = path.read_bytes().splitlines(keepends=True)
        error = json.loads(lines[0])
        error["status"] = "error"
        for rows in (
            lines[:-1],
            lines + [lines[0]],
            [line(error).encode(), *lines[1:]],
            lines[:-1] + [lines[-1][:20]],
        ):
            path.write_bytes(b"".join(rows))
            with self.assertRaises(ValueError):
                self.gather()
            self.assertFalse((self.out / self.run).exists())

    def test_discover_without_ml_incoming(self):
        from data06.retraining_boundary import build_plan
        from unittest.mock import Mock

        env, _ = self.auto_inputs()
        (self.src / "incoming").rename(self.root / "not-mounted")
        bucket = "s3://example/"
        keys = []
        for cutoff, ref in self.plan["audits"].items():
            name = (
                self.run
                if cutoff == MONTH_END
                else self.run + "-20191127" + cutoff[11:13]
            )
            key = f"quality/{name}/{ref['snapshot_id']}/1.json"
            keys.append({"Key": key})
            audit = json.loads(self.audits[ref["uri"]])
            self.audits[bucket + key] = line(dict(audit, run_id=name)).encode()
        client = Mock()
        client.get_paginator.return_value.paginate.side_effect = lambda **kw: [
            {"Contents": [v for v in keys if v["Key"].startswith(kw["Prefix"])]}
        ]

        def discover():
            return build_plan(
                self.src.parent, self.run, env, self.audits.__getitem__, client
            )

        keys.append(keys[0])
        with self.assertRaises(ValueError):
            discover()
        keys.pop()
        self.assertEqual(len(json.loads(discover().read_bytes())["audits"]), 4)

    def test_incomplete_or_foreign_plan(self):
        _, build = self.auto_inputs()
        path = next((self.src / "incoming").glob("*/common-request.json"))
        doc = json.loads(path.read_bytes())
        for change in (
            dict(replay_run_id="other"),
            dict(delta_versions={"silver_behavior": 4}),
            dict(audit_attempt=True),
        ):
            path.write_text(line(dict(doc, **change)), encoding="utf8")
            with self.assertRaises(ValueError):
                build()
        path.unlink()
        with self.assertRaises(ValueError):
            build()
        self.assertFalse((self.src.parent / "plans" / (self.run + ".json")).exists())

    def test_incomplete_coverage(self):
        path = Path(self.plan["completion"])
        record = json.loads(path.read_bytes())
        record["source_end_offsets"]["0"] += 1
        path.write_text(line(record), encoding="utf8")
        with self.assertRaises(ValueError):
            self.gather()
        self.assertFalse((self.out / self.run).exists())

    def test_final_at_evaluation_end_is_excluded(self):
        for cutoff in _TIMES:
            start, end = windows(cutoff)["rec_model"]
            row = dict(read_at_utc=start, truth_final_at_utc=end)
            bounds = {"evaluation": (utc(start), utc(end))}
            self.assertIsNone(eligible_split(row, bounds))

    def test_missing_requests(self):
        Path(self.plan["responses"]).write_text("", encoding="utf8")
        with self.assertRaises(ValueError):
            self.gather()
        self.assertFalse((self.out / self.run).exists())
