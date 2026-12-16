"""Forced SSH command on the control plane. Only run a local, run-specific #286 plan."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

PREFIX = "day-close.team5.io/"


def plan_for(base, run, day, topic):
    plan = json.loads((base / "launch-plan.json").read_text())
    positions = json.loads((base / "start-offsets.json").read_text())
    cmd = list(plan["command_without_start_offsets"])

    def option(name, default=None):
        if cmd.count(name) > 1:
            raise ValueError("Duplicate plan option")
        return cmd[cmd.index(name) + 1] if name in cmd else default

    if (plan.get("run_id") != run or positions.get("run_id") != run
            or option("--run-id") != run or option("--action-topic") != topic
            or not all(x in cmd for x in ("--submit", "--online", "--automatic"))
            or "--start-offsets" in cmd or option("--namespace", "default") != "default"
            or not option("--silver-root", "").startswith("s3a://")):
        raise ValueError("Mismatched or incomplete #286 launch plan")
    offsets = positions["behavior"]
    if not isinstance(offsets, dict) or not offsets or not all(
            k.isdecimal() and type(v) is int and v >= 0 for k, v in offsets.items()):
        raise ValueError("Invalid replay start offsets")
    attempt = int(option("--attempt", "1")) if option("--retry-day") == day else 1
    single = [arg for arg in cmd if arg != "--watch"]
    return single + ["--start-offsets", json.dumps(offsets)], attempt, option("--silver-root").rstrip("/")


def get_job(name):
    result = subprocess.run(
        ["kubectl", "-n", "default", "--request-timeout=10s", "get", "job", name,
         "--ignore-not-found", "-o", "json"], capture_output=True, check=True, timeout=15)
    return json.loads(result.stdout) if result.stdout.strip() else None


def failed_stages(name, uid, stages):
    """Report the last failed pod without sending container logs/secrets to Airflow."""
    result = subprocess.run(
        ["kubectl", "-n", "default", "--request-timeout=10s", "get", "pods",
         "-l", "job-name=" + name, "-o", "json"], capture_output=True, timeout=15)
    if result.returncode:
        return {}
    pods = [p for p in json.loads(result.stdout)["items"]
            if any(ref.get("uid") == uid for ref in p["metadata"].get("ownerReferences", []))]
    if not pods:
        return {}
    status = max(pods, key=lambda p: p["metadata"]["creationTimestamp"])["status"]
    outcomes = {name: "not_completed" for name in stages}
    for group in ("initContainerStatuses", "containerStatuses"):
        for container in status.get(group, []):
            exit_code = container["state"].get("terminated", {}).get("exitCode")
            if exit_code is not None and container["name"] in outcomes:
                outcomes[container["name"]] = "success" if exit_code == 0 else f"exit-{exit_code}"
    return outcomes


def reconcile(request, plans):
    run, boundary = request["replay_run_id"], request["boundary_id"]
    at = datetime.fromisoformat(request["boundary_time_utc"].replace("Z", "+00:00"))
    if (not re.fullmatch("[a-z0-9-]{1,63}", run) or not re.fullmatch("[a-f0-9]{64}", boundary)
            or at.tzinfo != timezone.utc or any((at.hour, at.minute, at.second, at.microsecond))):
        raise ValueError("Invalid replay identity")
    day = (at - timedelta(days=1)).date().isoformat()
    command, attempt, silver = plan_for(plans / run, run, day, request["behavior_topic"])
    name = f"day-close-{hashlib.sha256(run.encode()).hexdigest()[:12]}-{day}-a{attempt}-auto"
    reply = dict(job=name, run_id=run, day=day, boundary_id=boundary, attempt=attempt,
                 silver=f"{silver}/{run}/silver_behavior", status="waiting")
    job = get_job(name)
    if job is None:
        # The original runner reads Redis itself. Never pass shell fragments or offsets from SSH.
        subprocess.run(command, check=True, timeout=90, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL)
        job = get_job(name)
        if job is None:
            return reply  # Delta/decision processing not yet caught up.
    annotations = job["metadata"]["annotations"]
    expected = {"run-id": run, "utc-day": day, "boundary-id": boundary, "attempt": str(attempt)}
    if any(annotations.get(PREFIX + k) != v for k, v in expected.items()):
        raise ValueError("Conflicting #286 job")
    pod = job["spec"]["template"]["spec"]
    stages = [c["name"] for c in pod["initContainers"]]
    if (stages != ["wait-for-processing", "quality", "rank", "interest"]
            or not annotations.get(PREFIX + "online-redis-secret")
            or not any(c["name"] == "publish" for c in pod["containers"])):
        raise ValueError("Expected online day-close with processing and quality guards")
    conditions = {c["type"] for c in job.get("status", {}).get("conditions", []) if c["status"] == "True"}
    if "Failed" in conditions:
        reply.update(status="failed", stages=failed_stages(name, job["metadata"]["uid"], stages + ["publish"]))
    elif "Complete" in conditions:
        reply.update(status="complete")
    return reply


if __name__ == "__main__":
    if os.getenv("SSH_ORIGINAL_COMMAND") != "airflow-day-close":
        raise SystemExit("Only airflow-day-close is permitted")
    print(json.dumps(reconcile(json.load(sys.stdin), Path.home() / ".config/airflow-286")))
