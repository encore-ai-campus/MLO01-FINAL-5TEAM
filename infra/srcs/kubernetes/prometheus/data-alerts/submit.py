"""Submit one completed day and its drift statistics. Read-only unless --publish."""
import argparse
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path


def kubectl(*arguments, content=None):
    proc = subprocess.run(
        ["kubectl", "-n", "default", *arguments],
        input=content, capture_output=True, timeout=30, check=True,
    )
    return json.loads(proc.stdout)


def verified_snapshot(job, data):
    ann = job["metadata"]["annotations"]
    status = job["status"]
    container = job["spec"]["template"]["spec"]["containers"][0]
    if (container["name"] != "publish" or container["args"][-1] != "publish"
            or status.get("succeeded") != 1
            or not any(c["type"] == "Complete" and c["status"] == "True"
                       for c in status["conditions"])):
        raise ValueError("The daily publish Job has not completed")
    for key, field in [("run_id", "run-id"), ("day_utc", "utc-day"),
                       ("revision", "revision"), ("audit_attempt", "attempt")]:
        if str(data[key]) != ann["day-close.team5.io/" + field]:
            raise ValueError("Job mismatch: " + key)
    required = {"run_id", "day_utc", "revision", "audit_attempt", "delta_table",
                "delta_version", "drift_report"}
    if set(data) != required:
        raise ValueError("Unexpected report fields")
    return dict(data, published=True)


def submit(job_name, data, publish=False):
    if not re.fullmatch(r"day-close-[a-z0-9-]+", job_name):
        raise ValueError("Invalid day-close job name")
    job = kubectl("get", "job", job_name, "-o", "json")
    snapshot = verified_snapshot(job, data)
    preview, = kubectl(
        "exec", "-i", "deploy/data-alerts", "-c", "data-alerts", "--",
        "python", "-B", "/policy/dispatch.py", "--preview",
        content=json.dumps([snapshot], allow_nan=False).encode(),
    )
    print(json.dumps({"evaluation": preview[0], "alerts": len(preview[1])}))
    if not publish:
        return
    cm = kubectl("get", "cm", "data-alerts-published", "-o", "json")
    current = json.loads((cm.get("data") or {}).get("report.json", "{}"))
    if current.get("test"):
        raise ValueError("A test is still active")
    if current.get("snapshot") == snapshot:
        print("Same report already selected")
        return
    if current:
        old = current["snapshot"]
        def order(x):
            return x["day_utc"], x["revision"], x["audit_attempt"]
        if old["run_id"] != snapshot["run_id"] or order(old) >= order(snapshot):
            raise ValueError("Refusing to overwrite a different run or a newer/equal attempt")
    event = dict(snapshot=snapshot, test=False, startsAt=datetime.now(timezone.utc).isoformat())
    patch = [
        {"op": "test", "path": "/metadata/resourceVersion", "value": cm["metadata"]["resourceVersion"]},
        {"op": "add", "path": "/data", "value": {"report.json": json.dumps(event, allow_nan=False)}},
    ]
    kubectl("patch", "cm", "data-alerts-published", "--type=json",
            "--patch-file=/dev/stdin", "-o", "json", content=json.dumps(patch).encode())
    print("Selected for evaluation. Verify the receiver before submitting a later day.")


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("job")
    args.add_argument("report", type=Path)
    args.add_argument("--publish", action="store_true")
    options = args.parse_args()
    submit(options.job, json.loads(options.report.read_bytes()), options.publish)
