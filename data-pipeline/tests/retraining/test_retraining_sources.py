"""Exercise the same entry point as the ML worker with a disposable replay."""

import json
import os
from unittest.mock import patch, Mock
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pyarrow as pa
import pyarrow.parquet as pq

from data06.export_retraining import decode, digest
from data06.prepare_retraining import History, prepare, require_month_end, MONTH_END
from hashlib import sha256
from reco.replay_resume import boundary_context, canonical, request_id
from verify_retraining_export import encode, make_sample


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".parquet":
        pq.write_table(pa.Table.from_pylist(data), path)
    else:
        path.write_bytes(data if isinstance(data, bytes) else encode(data))


class SourceTests(unittest.TestCase):
    def test_monthly_gate(self):
        client = Mock()
        run = "nov-replay"
        context = boundary_context(run, MONTH_END, "actions", {"0": 25})
        key = context["boundary_id"]
        signal = dict(
            context,
            schema_version=1,
            command="resume_at_boundary",
            request_id=request_id(key),
            issued_at_utc=MONTH_END,
        )
        result = dict(
            day="2019-11-30",
            quality="pass",
            interest="success",
            fallback="success",
            completion_sha256="a" * 64,
            quality_key="audit",
        )
        client.hgetall.return_value = {}
        with self.assertRaises(ValueError):
            require_month_end(client, run)
        client.hgetall.return_value = {key: encode(dict(signal=signal, result=result))}
        client.hget.return_value = None
        with self.assertRaises(ValueError):
            require_month_end(client, run)
        client.hget.return_value = encode(
            dict(
                signal,
                state="resumed",
                logical_resume_count=1,
                signal_sha256=sha256(canonical(signal).encode()).hexdigest(),
            )
        )
        require_month_end(client, run)
        with self.assertRaises(ValueError):
            require_month_end(client, "other")

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(
            patch.dict(
                os.environ,
                ML_RETRAINING_OUTPUT_ROOT=str(self.root),
                ML_CONVERSION_RUN_SPEC="",
                ML_RECOMMENDATION_INPUT_MANIFEST="",
            )
        )
        self.run = "FORMAT_ONLY_329"
        self.src = self.root / "input" / self.run
        self.audits, cuts = {}, {}

        def add(name, value):
            if "/recommendation/" not in name:
                write(self.src / name, value)

        base = make_sample(self.run, add, self.audits, cuts, ([], []))
        for t, record in cuts.items():
            write(
                self.src / t[11:13] / "purchase/audit_uri.txt",
                record["audit_uri"].encode(),
            )
        write(
            self.src / "interest_batches.json",
            dict(replay_run_id=self.run, batches=record["interest_batches"]),
        )
        self.requests, self.events, self.sessions = [], [], []
        for i, when in enumerate(["02T00", "22T00", "27T06", "27T12", "27T18"]):
            at = f"2019-11-{when}:00:00Z"
            key = dict(base, session_id=str(i))
            self.events.append(
                dict(
                    key,
                    event_id=f"e{i}",
                    event_time_utc=at,
                    raw_session_id=str(i),
                    source_file="nov",
                    source_row=i,
                    product_id=123,
                    price=2,
                    event_type="view",
                )
            )
            self.requests.append(
                dict(
                    key,
                    event_id=f"e{i}",
                    request_id=f"q{i}",
                    visible_event_count=i + 1,
                    read_at_utc=at,
                    browser_purchase_ids=[],
                    excluded_ids=[],
                    retriever_version="active",
                )
            )
            self.sessions.append(
                dict(
                    key,
                    has_late=False,
                    label_status="confirmed",
                    last_event_at_utc=at,
                    confirmed_at_utc=at,
                )
            )
        self.events.append(
            dict(
                self.events[-1],
                event_id="purchase",
                event_type="purchase",
                event_time_utc="2019-11-27T18:01:00Z",
                source_row=5,
            )
        )
        self.sessions[-1].update(
            last_event_at_utc="2019-11-27T18:01:00Z",
            confirmed_at_utc="2019-11-27T18:31:01Z",
        )

    def export(self):
        write(self.src / "events.parquet", self.events)
        write(self.src / "sessions.parquet", self.sessions)
        write(self.src / "requests.jsonl", b"".join(map(encode, self.requests)))
        return prepare(
            self.src.parent,
            self.root / "prepared",
            self.root / "exports",
            self.run,
            self.audits.__getitem__,
        )

    def test_generate_and_retry(self):
        target = self.export()
        spec = decode((self.root / "prepared" / self.run / "sources.json").read_bytes())
        self.assertEqual(len(spec["files"]), 33)
        for h in ("00", "06", "12"):
            p = target / h / "recommendation" / (h + "-requests.review.jsonl")
            records = [json.loads(line) for line in p.read_text().splitlines()]
            self.assertEqual(
                {r["split"] for r in records}, {"training", "validation", "evaluation"}
            )
        self.assertEqual(records[-1]["eligible_purchase_ids"], [123])
        self.assertEqual(records[-1]["visible_event_count"], 5)
        self.assertEqual(self.export(), target)
        self.assertEqual(
            digest(target / "data.json"),
            (target / "data.json.sha256").read_text().strip(),
        )
        self.requests[0]["request_id"] = "different"
        with self.assertRaises(FileExistsError):
            self.export()

    def test_reject_before_marker(self):
        for change in [
            dict(replay_run_id="other"),
            dict(visible_event_count=2),
            dict(user_id="1"),
            dict(request_id="q1"),
        ]:
            original = self.requests[0]
            self.requests[0] = dict(original, **change)
            with self.assertRaises(ValueError):
                self.export()
            self.requests[0] = original
        self.sessions[-1]["has_late"] = True
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(
            (self.root / "exports" / self.run / "data.json.sha256").exists()
        )

    def test_reviewed_truth(self):
        history = History()
        for row in self.events:
            history.observe(row, self.run)
        last = self.sessions[-1]
        item = dict(
            self.requests[-1],
            truth_final_at_utc=last["confirmed_at_utc"],
            last_raw_session_event_utc=last["last_event_at_utc"],
            eligible_purchase_ids=[123],
        )
        self.assertEqual(history.resolve(item, None)["eligible_purchase_ids"], [123])
        with self.assertRaises(ValueError):
            history.resolve(dict(item, eligible_purchase_ids=[456]), None)
