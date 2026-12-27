"""Evaluate a published day using #246, then notify the existing Alertmanager."""
import json
import logging
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import ProxyHandler, HTTPRedirectHandler, Request, build_opener

import alert_policy

SOURCE = Path("/published/report.json")
BASE = Path("/reports")
URL = "http://obs273-alertmanager.kube-system.svc:9093/api/v2/alerts"
ALERTS = {"quality": "team5_data_quality", "drift": "team5_data_input_drift"}
UTC = timezone.utc


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def identity(report):
    if report.get("published") is not True:
        raise ValueError("Published snapshot required")
    run = report["run_id"]
    if not isinstance(run, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", run):
        raise ValueError("Invalid run")
    day = date.fromisoformat(report["day_utc"])
    if day.isoformat() != report["day_utc"] or report["delta_table"] != "silver_behavior":
        raise ValueError("Wrong input")
    for k in ("delta_version", "revision", "audit_attempt"):
        if type(report[k]) is not int or report[k] < (0 if k == "delta_version" else 1):
            raise ValueError(k)
    names = ("run_id", "day_utc", "delta_table", "delta_version", "audit_attempt")
    return {name: str(report[name]) for name in names}


def read_quality(report, root=BASE):
    identity(report)
    folder = root / report["run_id"] / report["day_utc"] / f"r{report['revision']}"
    path = folder / "quality" / f"attempt-{report['audit_attempt']}" / "verification.json"
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Unexpected path")
    try:
        if path.stat().st_size > 1048576:
            raise ValueError("Invalid report size")
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    fields = {"run_id": "run_id", "attempt": "audit_attempt", "utc_day": "day_utc",
              "delta_version": "delta_version"}
    if any(str(data.get(a)) != str(report[b]) for a, b in fields.items()):
        raise ValueError("Mismatched snapshot")
    return data.get("check_rows")


def signals(area, result, policy):
    if result["state"] != "unmeasured":
        return ALERTS[area], result["signals"]
    reason = result.get("observation_status", "missing_report")
    details = {"id": area, "level": "warning", "reason": reason}
    if reason == "insufficient_data":
        details.update(measurement=min(result["row_counts"].values()),
                       threshold=policy["drift"]["min_rows"], comparison="<")
    return "team5_data_monitoring_unavailable", [details]


def make_alert(labels, alertname, signal):
    key = signal["id"]
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key):
        raise ValueError("Unexpected signal")
    op = ">=" if signal["reason"] == "drift_threshold_exceeded" else ""
    value = signal.get("measurement")
    return {
        "labels": dict(labels, alertname=alertname, severity=signal["level"], signal=key),
        "annotations": {
            "summary": signal["reason"],
            "observed_value": str(value) if value is not None else "N/A",
            "comparison": signal.get("comparison", op),
            "threshold": str(signal.get("threshold", "N/A")),
        },
    }


def evaluate(report, rows, *, test):
    policy = alert_policy.load_policy()
    labels = dict(identity(report), origin="data-pipeline", test=str(test).lower())
    if report["day_utc"] < "2019-11-18":
        policy["required_check_ids"].remove("source_identity_contract")
    verdict = alert_policy.assess(rows, report.get("drift_report"), policy)
    notifications = {}
    for area in ALERTS:
        name, items = signals(area, verdict[area], policy)
        for item in items:
            alert = make_alert(labels, name, item)
            notifications[tuple(sorted(alert["labels"].items()))] = alert
    return {a: verdict[a]["state"] for a in ALERTS}, list(notifications.values())


def assess(report, *, test):
    return evaluate(report, read_quality(report), test=test)


def deliver(batch):
    if not batch:
        return
    req = Request(URL, data=json.dumps(batch, allow_nan=False).encode(),
                  headers={"Content-Type": "application/json"}, method="POST")
    with build_opener(NoRedirect(), ProxyHandler({})).open(req, timeout=8) as reply:
        if reply.status // 100 != 2:
            raise OSError("Alertmanager delivery failed")


def parse_event(event):
    if type(event.get("test")) is not bool:
        raise ValueError("Use an explicit test flag")
    started = datetime.fromisoformat(event["startsAt"])
    if started.tzinfo is None or started > datetime.now(UTC) + timedelta(seconds=15):
        raise ValueError("Invalid delivery time")
    if event["test"] and datetime.now(UTC) > started + timedelta(minutes=5):
        return []
    report = event["snapshot"]
    states, alerts = assess(report, test=event["test"])
    if event["test"] and (
        [(a["labels"]["signal"], a["labels"]["severity"]) for a in alerts]
        != [("session_p99_seconds", "warning"), ("event_hour_utc:psi", "critical")]
    ):
        raise ValueError("Unexpected #246 test signals")
    logging.info("evaluation %s %s %s %s", identity(report), states, len(alerts), event["test"])
    return [dict(a, startsAt=started.isoformat()) for a in alerts]


def dispatch(previous, current):
    def key(alert):
        return tuple(sorted(alert["labels"].items()))
    keep = {key(a) for a in current}
    now = datetime.now(UTC)
    batch = [dict(a, endsAt=now.isoformat()) for a in previous if key(a) not in keep]
    for a in current:
        end = now + timedelta(minutes=4)
        if a["labels"]["test"] == "true":
            end = datetime.fromisoformat(a["startsAt"]) + timedelta(minutes=5)
        batch.append(dict(a, endsAt=end.isoformat()))
    deliver(batch)


def _refresh(raw, prior, previous):
    event = json.loads(raw)
    current = parse_event(event) if event else []
    dispatch(previous, current)
    if prior != raw:
        logging.info("accepted selection, active alerts %d", len(current))
    return current


def watch():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    prior, previous, next_refresh = None, [], 0
    while True:
        try:
            raw = SOURCE.read_bytes() if SOURCE.is_file() else b'{}'
            if raw != prior or time.monotonic() >= next_refresh:
                current = _refresh(raw, prior, previous)
                prior, previous, next_refresh = raw, current, time.monotonic() + 60
        except Exception as exc:
            logging.error("Evaluation or delivery failed: %s", type(exc).__name__)
            time.sleep(10)
        time.sleep(3)


if __name__ == "__main__":
    if sys.argv[1:] == ["--preview"]:
        print(json.dumps([assess(r, test=True) for r in json.load(sys.stdin)]))
    elif len(sys.argv) == 1:
        watch()
    else:
        raise SystemExit("Use --preview for offline checks")
