"""Offline verifier for Plane 314. Does not contact AWS, Kafka or Redis."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path

STEPS = ("catalog", "interval", "topics", "bundle", "current", "fallback", "grafana")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def index(records):
    result = {}
    for row in records:
        key = row["v"]["event_id"]
        require(key and key not in result, "missing or repeated event_id")
        result[key] = row
    return result


def trace(proof, lines, run):
    source, refined = (index(proof[key]) for key in ("source", "refined"))
    require(source and source.keys() == refined.keys(), "source/refined event mismatch")
    writes = defaultdict(list)
    applied = defaultdict(list)
    for line in lines:
        if "DATA06_REDIS_APPLIED " in line:
            for partition, offset, broker, ack in json.loads(line.split("DATA06_REDIS_APPLIED ", 1)[1]):
                applied[partition, offset, broker].append(ack)
        if "DATA06_LATENCY " in line:
            a, b, c, d = json.loads(line.split("DATA06_LATENCY ", 1)[1])
            writes[a, b, c].append(d)
    seen = set()
    positions = set()
    rows = {}
    for key, raw in source.items():
        row = refined[key]
        value = row["v"]
        position = (raw["partition"], raw["offset"])
        require(value["run_id"] == run and value["status"] == "accepted", "run or status mismatch")
        require(position not in positions and position == (
            value["origin_partition"], value["origin_offset"]), "origin mismatch")
        positions.add(position)
        require(str(raw["v"]["product_id"]) == str(value["product_id"]), "product mismatch")
        for name in ("event_type", "replay_run_id"):
            require(raw["v"].get(name) == value.get(name), "payload mismatch: " + name)
        require(raw["v"].get("source", "replay") == value.get("source", "replay"), "source mismatch")
        require(raw["timestamp"][1] == value["origin_broker_ms"], "broker time mismatch")
        stamp = raw["timestamp"][1], value["decision_ms"], row["timestamp"][1]
        if applied:
            matches = applied.get((*position, stamp[0]), [])
            require(len(matches) == 1 and matches[0] in writes[stamp], "Redis position mismatch: " + key)
            ack = matches[0]
            writes[stamp].remove(ack)
        else:
            require(stamp not in seen and len(writes[stamp]) == 1, "missing or ambiguous Redis ack: " + key)
            ack = writes[stamp][0]
        seen.add(stamp)
        times = [*stamp, ack]
        require(all(type(t) is int and t > 0 for t in times) and times == sorted(times),
                "clock order invalid: " + key)
        rows[key] = dict(product_id=str(value["product_id"]), event_type=value["event_type"],
                         source=value.get("source", "replay"), session_id=value["session_id"],
                         revision=f"{run}:{position[0]}:{position[1]}",
                         kafka_ms=times[0], decision_ms=times[1], refined_ms=times[2],
                         redis_ack_ms=times[3], elapsed_ms=times[3]-times[0],
                         match="position" if applied else "timestamp_tuple")
    return rows


def verify_home(rows, screen):
    views = screen["view_ids"]
    require(len(views) == len(set(views)) == 3, "expected three views")
    events = [rows[k] for k in views]
    require(len({r["product_id"] for r in events}) == 3 and
            all(r["source"] == "web" and r["event_type"] == "view" for r in events),
            "expected three distinct web products")
    session = events[-1]["session_id"]
    require(session and all(r["session_id"] == session for r in events), "session mismatch")
    require(all(a["kafka_ms"] < b["kafka_ms"] for a, b in zip(events, events[1:])), "view order")
    redis = screen["redis"]
    features = redis["features"]
    if isinstance(features, str):
        features = json.loads(features)
    require(redis["key"] == f"rec:feat:session:{session}" and features["last_event_id"] == views[-1],
            "third event missing in Redis")
    before, after = screen["before"], screen["after"]
    for home, event in zip((before, after), events[1:]):
        require(home["request_id"] and home["session_id"] == session and
                home["feature_revision"] == event["revision"] and home["is_fallback"] is False and
                home["recommendations"], "home response not linked to expected feature")
    require(after["feature_revision"] == redis["feature_revision"], "stale Redis revision")
    require(before["request_id"] != after["request_id"] and
            list(map(str, before["recommendations"])) != list(map(str, after["recommendations"])),
            "home did not change")
    return dict(third_event_id=views[-1], revision=redis["feature_revision"],
                request_id=after["request_id"])


def prep(records):
    require([r["step"] for r in records] == list(STEPS), "missing or unordered inputs")
    end = 0
    result = []
    for row in records:
        require(row["reference"].strip() and end <= row["start_ms"] <= row["end_ms"],
                "missing reference or invalid time")
        end = row["end_ms"]
        result.append({**row, "elapsed_ms": end - row["start_ms"]})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("run")
    parser.add_argument("--trace-only", action="store_true")
    parser.add_argument("--replay-run")
    args = parser.parse_args()

    def read(name):
        return (args.directory / name).read_text(encoding="utf-8-sig")

    rows = trace(json.loads(read("proof.json")), read("times.txt").splitlines(), args.run)
    result = dict(run=args.run, captured=datetime.now(timezone.utc).isoformat(),
                  traced=len(rows), events=rows, scope="trace-only")
    if not args.trace_only:
        require(args.replay_run, "specify --replay-run and provide replay/ evidence")
        replay = trace(json.loads(read("replay/proof.json")), read("replay/times.txt").splitlines(),
                       args.replay_run)
        require(all(r["source"] == "replay" for r in replay.values()), "expected replay events")
        result["replay"] = dict(run=args.replay_run, traced=len(replay), events=replay)
        result["home"] = verify_home(rows, json.loads(read("screen.json")))
        result["prep"] = prep(json.loads(read("prep.json")))
        result["scope"] = "trace-home-prep"
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
