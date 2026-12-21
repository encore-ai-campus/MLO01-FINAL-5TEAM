"""Compare a complete, single-run Kafka JSONL capture with its DB 0 snapshot."""
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import argparse
import json


def timestamp(text):
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.utcoffset() is None:
        raise ValueError("Timezone required")
    return value.astimezone(timezone.utc)


def compare(records, snapshot, *, run, model):
    if (snapshot["run"], snapshot["model"], snapshot["slot"]) != (run, model, 10):
        raise ValueError("Unexpected Redis scope")
    cutoff = timestamp(snapshot["cutoff"])
    by_id = {}
    for row in records:
        if (row.get("schema_version") != "3" or row.get("is_exploration") is not True
                or row.get("source") != "web" or row.get("position") != 10
                or row.get("replay_run_id") != run or row.get("rec_model_version") != model
                or row.get("is_fallback") is True or timestamp(row["replay_clock_at"]) >= cutoff):
            continue
        if by_id.setdefault(row["log_id"], row) != row:
            raise ValueError("Conflicting Kafka payloads")
    shows = {k: r for k, r in by_id.items()
             if r["log_type"] == "impression" and r.get("is_fallback") is False}
    clicked = set()
    for row in by_id.values():
        if row["log_type"] != "click":
            continue
        parent = shows.get(row["impression_id"])
        if parent is None or any(parent[k] != row[k] for k in
                                 ("raw_session_id", "request_id", "product_id")):
            raise ValueError("Unmatched click in capture")
        if any(timestamp(row[k]) < timestamp(parent[k]) for k in ("replay_clock_at", "produced_at")):
            raise ValueError("Click precedes impression")
        clicked.add(parent["log_id"])
    totals = Counter(str(r["product_id"]) for r in shows.values())
    hits = Counter(str(shows[k]["product_id"]) for k in clicked)
    direct = {k: [v, hits[k]] for k, v in totals.items()}
    if not clicked or direct != snapshot["items"]:
        raise ValueError("Need a clicked impression and matching counts for all products")
    return {"impressions": len(shows), "clicked_impressions": len(clicked),
            "products": len(totals), "mismatches": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--run", required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    with args.capture.open(encoding="utf-8-sig") as stream:
        print(json.dumps(compare((json.loads(line) for line in stream if line.strip()),
                                 json.loads(args.snapshot.read_text(encoding="utf-8-sig")),
                                 run=args.run, model=args.model)))
