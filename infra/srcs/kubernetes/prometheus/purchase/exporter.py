"""Expose one explicitly selected #242 replay hour from an immutable export."""
import argparse
import hashlib
import json
import math
from collections import Counter
from datetime import datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from prometheus_client import CollectorRegistry, Gauge, start_http_server

RUN = "nov-full-20261212"
MODEL = "conversion-2026.12.03-1"
SNAPSHOT = "ml08-3f80b5b86a73317bdf14f6fd"
PREFIX = "purchase/prediction_outcomes/"


def read_hour(folder, start, flat=False):
    report = json.loads((folder / "export-report.json").read_bytes())
    if (report["run_id"], report["snapshot_id"]) != (RUN, SNAPSHOT):
        raise ValueError("Unexpected replay or snapshot")
    files = {key: meta for key, meta in report["files"].items()
             if key.startswith(PREFIX) and key.endswith(".parquet")}
    if len(files) != 128:
        raise ValueError("Incomplete snapshot")
    begin = start.replace(tzinfo=None)
    end = begin + timedelta(hours=1)
    columns = ["replay_run_id", "snapshot_id", "model_version", "fixture_only", "predicted_at",
               "source", "status", "prediction_id", "visit_id", "label", "prediction_probability"]
    for key, meta in files.items():
        name = Path(key).name
        if key != PREFIX + name:
            raise ValueError("Unexpected partition path")
        data = (folder / (name if flat else key)).read_bytes()
        if hashlib.sha256(data).hexdigest() != meta["sha256"]:
            raise ValueError("Snapshot checksum mismatch")
        table = pq.read_table(pa.BufferReader(data), columns=columns, use_threads=False)
        at = table["predicted_at"]
        selected = table.filter(pc.and_(pc.greater_equal(at, begin), pc.less(at, end)))
        for row in selected.to_pylist():
            if (row["replay_run_id"], row["snapshot_id"], row["model_version"], row["fixture_only"]) != (
                    RUN, SNAPSHOT, MODEL, False):
                raise ValueError("Unexpected prediction scope")
            if row["source"] == "replay" and row["status"] == "final":
                yield row


def weighted_ap(labels, scores, weights):
    """Integrate precision over recall jumps, treating equal scores as one threshold."""
    total_positive = math.fsum(w for y, w in zip(labels, weights) if y)
    if not total_positive:
        return math.nan
    ranked = sorted(zip(scores, labels, weights), reverse=True)
    positives = total = 0.0
    contributions = []
    for _, group in groupby(ranked, key=lambda entry: entry[0]):
        batch = list(group)
        hits = math.fsum(w for _, y, w in batch if y)
        positives += hits
        total += math.fsum(w for _, _, w in batch)
        contributions.append(hits * positives / total)
    return math.fsum(contributions) / total_positive


def weighted_brier(labels, scores, weights):
    if not weights:
        return math.nan
    errors = (w * (p - y) ** 2 for y, p, w in zip(labels, scores, weights))
    return math.fsum(errors) / math.fsum(weights)


def evaluate(rows, start):
    visits = Counter()
    ids = set()
    for row in rows:
        score = row["prediction_probability"]
        if (not row["prediction_id"] or row["prediction_id"] in ids or not row["visit_id"]
                or row["label"] not in (0, 1) or score is None or not 0 <= score <= 1):
            raise ValueError("Invalid finalized prediction")
        ids.add(row["prediction_id"])
        visits[row["visit_id"]] += 1
    labels = [row["label"] for row in rows]
    scores = [row["prediction_probability"] for row in rows]
    weights = [1 / visits[row["visit_id"]] for row in rows]
    return {
        "average_precision": weighted_ap(labels, scores, weights),
        "brier": weighted_brier(labels, scores, weights),
        "scored_visits": len(visits),
        "eligible": int(start.day > 1 and len(visits) >= 10 and set(labels) == {0, 1}),
    }


def registry(folder, window, flat=False):
    start = datetime.fromisoformat(window)
    if (start.tzinfo != timezone.utc or (start.year, start.month) != (2019, 11)
            or start.day > 20 or start.minute or start.second or start.microsecond):
        raise ValueError("Select a whole UTC hour from November 1–20, 2019")
    values = evaluate(list(read_hour(folder, start, flat)), start)
    output = CollectorRegistry()
    for name, value in values.items():
        metric = Gauge("team5_purchase_" + name, f"Historical replay {name} for one UTC hour",
                       ["run_id", "model_version", "window_start", "test"], registry=output)
        metric.labels(RUN, MODEL, start.isoformat(), "true").set(value)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", required=True, type=Path)
    parser.add_argument("--window", required=True)
    parser.add_argument("--flat", action="store_true", help="Use a flattened local copy")
    parser.add_argument("--bind", default="127.0.0.1")
    args = parser.parse_args()
    metrics = registry(args.folder, args.window, args.flat)
    server, thread = start_http_server(9112, addr=args.bind, registry=metrics)
    thread.join()
