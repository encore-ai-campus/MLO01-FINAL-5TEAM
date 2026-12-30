"""Offline contract checks for #329. No model fitting or publication."""

import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from data06.export_retraining import check_splits, check_versions


def sample_rows(hour):
    end = datetime(2019, 11, 27, hour, tzinfo=UTC)
    split = end - timedelta(days=6)
    step = timedelta(seconds=1)
    schedule = {
        "training": {
            "training_period_utc": ["2019-11-01T00:00:00Z", split.isoformat()]
        },
        "validation_start_utc": split.isoformat(),
    }
    rows = [
        {
            "request_id": "before",
            "split": "training",
            "read_at_utc": (split - step * 2).isoformat(),
            "truth_final_at_utc": (split - step).isoformat(),
        },
        {
            "request_id": "at",
            "split": "validation",
            "read_at_utc": split.isoformat(),
            "truth_final_at_utc": (end - step).isoformat(),
        },
    ]
    return schedule, end.isoformat(), rows


class TestExportBoundaries(unittest.TestCase):
    def test_versions(self):
        meta = {
            "input_version": "sequence-input-v1",
            "label_version": "purchase-label-v3",
        }
        self.assertEqual(len({check_versions(meta) for _ in range(4)}), 1)
        for key, value in meta.items():
            for broken in ({key: value}, {**meta, key: "different"}):
                with self.assertRaises(ValueError):
                    check_versions(broken)

    def test_actual_export_gate(self):
        tmp = self.enterContext(TemporaryDirectory())
        path = Path(tmp) / "requests.jsonl"
        for hour in (0, 6, 12):
            schedule, cutoff, rows = sample_rows(hour)

            def inspect(items, schedule=schedule, cutoff=cutoff):
                path.write_text(
                    "".join(json.dumps(r) + "\n" for r in items), encoding="utf8"
                )
                return check_splits(path, schedule, cutoff)

            self.assertEqual(inspect(rows), {"training": 1, "validation": 1})
            first, last = rows
            for invalid in (
                [first],
                [last],
                rows + [last],
                [dict(first, truth_final_at_utc=last["read_at_utc"]), last],
                [first, dict(last, truth_final_at_utc=cutoff)],
                [first, dict(last, split="training")],
                [first, dict(last, truth_final_at_utc=first["read_at_utc"])],
            ):
                with self.assertRaises(ValueError):
                    inspect(invalid)
