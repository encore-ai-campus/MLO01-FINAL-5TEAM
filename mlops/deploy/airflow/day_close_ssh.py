"""Forced SSH command on the control plane. Only run a local, run-specific #286 plan."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

PREFIX = "day-close.team5.io/"


def single_command(cmd):
    single = [arg for arg in cmd if arg != "--watch"]
    if os.getenv("DAY_CLOSE_RELEASE_TEMPLATE") == "true" and "--release-template" not in single:
        single.append("--release-template")
    if "--release-template" in single:
        # The old per-run wrapper assumes a batch-code volume and fixed verifier arguments.
        if single.count("--release-template") != 1 or any(
                PurePosixPath(arg).name == "boundary_entry.py" for arg in single):
            raise ValueError("Release templates cannot use duplicate flags or the legacy boundary wrapper")
    return single


def plan_for(base, request, day):
    run, topic = request["replay_run_id"], request["behavior_topic"]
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
            or "--start-offsets" in cmd or any(x.startswith("--") and "=" in x for x in cmd)
            or option("--namespace", "default") != "default"
            or not option("--silver-root", "").startswith("s3a://")):
        raise ValueError("Mismatched or incomplete #286 launch plan")
    offsets = positions["behavior"]
    if not isinstance(offsets, dict) or not offsets or not all(
            k.isdecimal() and type(v) is int and v >= 0 for k, v in offsets.items()):
        raise ValueError("Invalid replay start offsets")
    ends = request["behavior_end_offsets"]
    if set(offsets) != set(ends) or any(type(ends[p]) is not int or ends[p] < offsets[p] for p in offsets):
        raise ValueError("Invalid replay offset range")
    root = PurePosixPath(option("--receipt-root", "/state/day-close-input"))
    if not root.is_relative_to("/state") or ".." in root.parts:
        raise ValueError("Invalid processing evidence directory")
    receipt = root / run / day / f"processing-{request['boundary_id']}.json"
    state = (option("--state-pod", "deployment/delta-loader"), option("--state-container", "driver"))
    # Only the validated attempt and UTC day may override the VM's fixed arguments.
    attempt = request.get("attempt", 1)
    if type(attempt) is not int or not 1 <= attempt <= 9999:
        raise ValueError("Invalid day-close attempt")
    if option("--retry-day") == day and int(option("--attempt", "1")) != attempt:
        raise ValueError("Conflicting manual retry in #286 plan")
    if attempt > 1:
        for flag in ("--attempt", "--retry-day"):
            if option(flag) is not None:
                i = cmd.index(flag)
                del cmd[i:i + 2]
        cmd.extend(["--retry-day", day, "--attempt", str(attempt)])
    single = single_command(cmd)
    return (single + ["--start-offsets", json.dumps(offsets)], attempt, option("--silver-root").rstrip("/"),
            str(receipt), state, {p: [v, ends[p]] for p, v in offsets.items()})


def kubectl(*args):
    result = subprocess.run(
        ["kubectl", "-n", "default", "--request-timeout=10s", *args],
        capture_output=True, timeout=15)
    if result.returncode:
        error = result.stderr.lower()
        if any(msg in error for msg in (b"i/o timeout", b"connection reset by peer", b"connection refused",
                                        b"context deadline exceeded", b"serviceunavailable", b"toomanyrequests")):
            raise ConnectionError("Kubernetes temporarily unavailable")
        raise RuntimeError("Failed to read #286 job or evidence")
    return result.stdout


def get_job(name):
    body = kubectl("get", "job", name, "--ignore-not-found", "-o", "json")
    return json.loads(body) if body.strip() else None


def read_pin(state, path, request, bounds, silver):
    """Read the same write-once file as data09/run.py without exporting raw data to Airflow."""
    pod, container = state
    body = kubectl("exec", pod, "-c", container, "--", "cat", path)
    data = json.loads(body)
    version = data["delta_versions"]["silver_behavior"]
    if (type(version) is not int or version < 0 or data["boundary_id"] != request["boundary_id"]
            or data["replay_run_id"] != request["replay_run_id"]
            or data["complete_before_utc"] != request["boundary_time_utc"]
            or data["all_stages_drained"] is not True or data["coverage_checked"] is not True
            or json.dumps(data["source_end_offsets"], sort_keys=True) != json.dumps(bounds, sort_keys=True)):
        raise ValueError("Processing evidence does not match this replay boundary")
    return dict(delta_version=version, completion_sha256=hashlib.sha256(body).hexdigest(), silver=silver)


def failed_stages(name, uid, stages):
    """Only infrastructure disruptions with no application error qualify for a new Job."""
    pods = json.loads(kubectl("get", "pods", "-l", "job-name=" + name, "-o", "json"))["items"]
    pods = sorted((p for p in pods if any(ref.get("uid") == uid for ref in p["metadata"].get("ownerReferences", []))),
                  key=lambda p: p["metadata"]["creationTimestamp"])
    outcomes = {}
    transient = bool(pods)
    for pod in pods:
        status = pod["status"]
        if status.get("reason") not in {"Evicted", "NodeLost", "Shutdown"}:
            transient = False
        outcomes = {stage: "not_completed" for stage in stages}
        for group in ("initContainerStatuses", "containerStatuses"):
            for container in status.get(group, []):
                code = container["state"].get("terminated", {}).get("exitCode")
                if code is not None and container["name"] in outcomes:
                    outcomes[container["name"]] = "success" if code == 0 else f"exit-{code}"
                    if code != 0:
                        transient = False
    return outcomes, transient


def job_status(job, run, day, boundary, attempt, path):
    annotations = job["metadata"]["annotations"]
    expected = {"run-id": run, "utc-day": day, "boundary-id": boundary, "attempt": str(attempt),
                "completion-file": path}
    if any(annotations.get(PREFIX + k) != v for k, v in expected.items()):
        raise ValueError("Conflicting #286 job")
    pod = job["spec"]["template"]["spec"]
    stages = [c["name"] for c in pod["initContainers"]]
    if (stages != ["wait-for-processing", "quality", "rank", "interest"]
            or not annotations.get(PREFIX + "online-redis-secret")
            or not any(c["name"] == "publish" for c in pod["containers"])):
        raise ValueError("Expected online day-close with processing and quality guards")
    conditions = {c["type"] for c in job.get("status", {}).get("conditions", []) if c["status"] == "True"}
    if "Failed" in conditions and "Complete" in conditions:
        raise ValueError("Conflicting terminal Job conditions")
    status = "failed" if "Failed" in conditions else "complete" if "Complete" in conditions else "waiting"
    return status, stages + ["publish"]


def reconcile(request, plans):
    run, boundary = request["replay_run_id"], request["boundary_id"]
    at = datetime.fromisoformat(request["boundary_time_utc"].replace("Z", "+00:00"))
    if (not re.fullmatch("[a-z0-9-]{1,63}", run) or not re.fullmatch("[a-f0-9]{64}", boundary)
            or at.tzinfo != timezone.utc or any((at.hour, at.minute, at.second, at.microsecond))):
        raise ValueError("Invalid replay identity")
    day = (at - timedelta(days=1)).date().isoformat()
    command, attempt, root, path, state, bounds = plan_for(plans / run, request, day)
    silver = f"{root}/{run}/silver_behavior"
    prefix = f"day-close-{hashlib.sha256(run.encode()).hexdigest()[:12]}-{day}"
    name = f"{prefix}-a{attempt}-auto"
    reply = dict(job=name, run_id=run, day=day, boundary_id=boundary, attempt=attempt,
                 silver=silver, status="waiting")
    job = get_job(name)
    pin = request.get("pin")
    if attempt > 1 and not pin:
        raise ValueError("A retry requires the original Delta snapshot")
    if job is None:
        if request.get("published"):
            raise ValueError("Day already published without a matching Job")
        if request.get("observed_job"):
            raise ValueError("Previously observed Job disappeared")
        if attempt > 1:
            previous = get_job(f"{prefix}-a{attempt - 1}-auto")
            if not previous or job_status(previous, run, day, boundary, attempt - 1, path)[0] != "failed":
                raise ValueError("Previous Job has not failed")
            if read_pin(state, path, request, bounds, silver) != pin:
                raise ValueError("Pinned Delta snapshot changed before retry")
        # The original runner reads Redis itself. Never pass shell fragments or offsets from SSH.
        subprocess.run(command, check=True, timeout=90, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        job = get_job(name)
        if job is None:
            return reply
    status, stages = job_status(job, run, day, boundary, attempt, path)
    reply.update(status=status, observed_job=True)
    if status == "failed":
        outcomes, transient = failed_stages(name, job["metadata"]["uid"], stages)
        reply.update(stages=outcomes, transient=transient)
        if outcomes.get("wait-for-processing") != "success" and not pin:
            # Never advance the attempt if processing has not pinned the input yet.
            reply["transient"] = False
            return reply
    if status != "waiting":
        actual = read_pin(state, path, request, bounds, silver)
        if pin and actual != pin:
            raise ValueError("Pinned Delta snapshot changed")
        reply["pin"] = actual
    return reply


if __name__ == "__main__":
    if os.getenv("SSH_ORIGINAL_COMMAND") != "airflow-day-close":
        raise SystemExit("Only airflow-day-close is permitted")
    try:
        print(json.dumps(reconcile(json.load(sys.stdin), Path.home() / ".config/airflow-286")))
    except (ConnectionError, subprocess.TimeoutExpired):
        raise SystemExit(75)  # Temporary transport failure, query the same Job again.
