"""Close the paused UTC day with the shared day-close Job and resume that boundary."""

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

from ml.retraining.steps import utc
from mlops.replay_clock import live_clock
from reco.replay_resume import (
    boundary_context, canonical, publish_signal, request_id, timestamp,
    unique_object, validate_signal,
)


def _boundary(client, run, cutoff):
    raw = client.hget(f"rec:replay:boundaries:{run}", cutoff)
    if raw is None:
        # The producer enters batch wait before draining the last Kafka acknowledgements.
        return None
    record = json.loads(raw, object_pairs_hook=unique_object)
    context = boundary_context(run, cutoff, record["behavior_topic"], record["behavior_end_offsets"])
    if (type(record.get("schema_version")) is not int or record["schema_version"] != 1
            or record.get("record_kind") != "day_boundary"
            or record.get("offset_semantics") != "next_offset_exclusive"
            or any(record.get(key) != value for key, value in context.items())):
        raise ValueError("Expected this replay's complete UTC day boundary")
    return context


def _require_waiting(client, context):
    run = context["replay_run_id"]
    current = live_clock(client, run)
    clock = client.hgetall(f"rec:clock:{run}")
    checkpoint = client.hgetall(f"rec:replay:resume_checkpoint:{run}")
    if (not current or current["status"] != "waiting_daily_batch"
            or clock.get("status") != "waiting_daily_batch"
            or any(clock.get(key) != context[key] for key in (
                "replay_run_id", "boundary_time_utc", "behavior_topic", "boundary_id"))
            or json.loads(clock["behavior_end_offsets"]) != context["behavior_end_offsets"]
            or checkpoint.get("state") != "waiting" or checkpoint.get("boundary") != canonical(context)):
        raise ValueError("Replay must be paused for remote resume at this exact boundary")


def _wait_for_resume(client, signal):
    run = signal["replay_run_id"]
    field = signal["boundary_id"]
    digest = hashlib.sha256(canonical(signal).encode()).hexdigest()
    deadline = time.monotonic() + 30
    while True:
        raw = client.hget(f"rec:replay:resume_ack:{run}", field)
        if raw is not None:
            ack = json.loads(raw, object_pairs_hook=unique_object)
            if (ack.get("signal_sha256") != digest or ack.get("logical_resume_count") != 1
                    or any(ack.get(key) != signal[key] for key in (
                        "request_id", "boundary_id", "replay_run_id", "boundary_time_utc",
                        "behavior_topic", "behavior_end_offsets"))
                    or ack.get("state") not in {"accepted", "resumed"}):
                raise ValueError("Conflicting replay resume acknowledgement")
            if ack["state"] == "resumed":
                return
        if time.monotonic() >= deadline:
            raise TimeoutError("Replay did not acknowledge the day-close resume within 30 seconds")
        time.sleep(1)


def _ssh(context):
    mount = Path("/run/replay-ssh")
    with TemporaryDirectory() as folder:
        key = Path(folder) / "id_ed25519"
        shutil.copyfile(mount / key.name, key)
        key.chmod(0o600)
        response = subprocess.run([
            "ssh", "-T", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
            "-o", f"UserKnownHostsFile={mount / 'known_hosts'}", "-i", str(key),
            "control-plane@192.168.0.228", "airflow-day-close",
        ], input=canonical(context), text=True, capture_output=True, timeout=150)
    if response.returncode:
        raise RuntimeError(f"VM #286 request failed (SSH exit {response.returncode})")
    return json.loads(response.stdout, object_pairs_hook=unique_object)


def _day_close(context, client, s3):
    run = context["replay_run_id"]
    cutoff = timestamp(context["boundary_time_utc"])
    day = (cutoff - timedelta(days=1)).date().isoformat()
    result = _ssh(context)
    if (result["run_id"], result["day"], result["boundary_id"]) != (run, day, context["boundary_id"]):
        raise ValueError("SSH response belongs to another day or replay")
    logging.info("replay=%s day=%s job=%s state=%s", run, day, result["job"], result["status"])
    if result["status"] == "waiting":
        return None
    if result["status"] != "complete":
        raise RuntimeError(f"Day-close failed: {result['job']} {result.get('stages', {})}")
    raw = client.get(f"rec:day-close:{run}:manifest")
    if not raw:
        raise ValueError("Completed day-close Job has no publication manifest")
    published = json.loads(raw, object_pairs_hook=unique_object)
    version, quality = _publication(published, run, day, cutoff)
    _verify_quality(s3, quality, result, version)
    return {"day": day, "job": result["job"], "delta_version": version,
            "interest": "success", "fallback": "success", "quality": "pass",
            "quality_key": quality["key"]}


def _publication(published, run, day, cutoff):
    record = published["days"][day]
    version, quality = record["delta_version"], record["quality"]
    bucket = os.environ["MODEL_BUCKET"]
    root = f"day-close/{run}/{day}/r1"
    digest = quality["sha256"]
    fallback = record["fallback_sha256"]
    entries = [v for v in published["versions"] if utc(v["data_cutoff_at"]) == cutoff]
    if (published["replay_run_id"] != run or type(version) is not int or version < 0
            or not record["interest"].startswith(f"s3a://{bucket}/{root}/interest/")
            or not record["interest"].split("/")[-1]
            or not re.fullmatch("[0-9a-f]{64}", fallback)
            or len(entries) != 1 or entries[0]["sha256"] != fallback
            or entries[0]["key"] != f"fallback/{run}/{entries[0]['list_version']}/popular.json"
            or not re.fullmatch("[0-9a-f]{64}", digest)
            or quality["key"] != f"{root}/quality-{digest}.json"):
        raise ValueError("Day-close interest, popular list or quality receipt does not match")
    return version, quality


def _verify_quality(s3, quality, result, version):
    with s3.get_object(Bucket=os.environ["MODEL_BUCKET"], Key=quality["key"])["Body"] as stream:
        body = stream.read()
    if hashlib.sha256(body).hexdigest() != quality["sha256"]:
        raise ValueError("Day-close quality report checksum mismatch")
    report = json.loads(body, object_pairs_hook=unique_object)
    expected = dict(run_id=result["run_id"], utc_day=result["day"], delta_version=version, attempt=result["attempt"],
                    input=result["silver"])
    checks = report.get("check_rows")
    if (type(result["attempt"]) is not int or result["attempt"] < 1
            or report.get("downstream_allowed") is not True or not isinstance(checks, list) or not checks
            or any(not isinstance(row, dict) or row.get("result") not in ("pass", "warning") for row in checks)
            or any(report.get(k) != v or type(report[k]) is not type(v) for k, v in expected.items())):
        raise ValueError("Day-close quality gate failed or used a different snapshot")


def run_daily(client, replay_run_id, boundary_time_utc, s3):
    """Retry the same boundary safely, including a lost reply to the resume request."""
    context = _boundary(client, replay_run_id, boundary_time_utc)
    if context is None:
        return {"status": "waiting"}
    field = context["boundary_id"]
    key = f"rec:replay:daily_results:{replay_run_id}"
    saved = client.hget(key, field)
    if saved is None:
        _require_waiting(client, context)
        result = _day_close(context, client, s3)
        if result is None:
            return {"status": "waiting", **context}
        signal = dict(schema_version=1, command="resume_at_boundary", **context,
                      request_id=request_id(field),
                      issued_at_utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
        # Freeze the exact signal body and the verified result before issuing it.
        # A retry after the producer advances its clock must not publish a second time.
        client.hsetnx(key, field, canonical({"signal": signal, "result": result}))
        saved = client.hget(key, field)
    finished = json.loads(saved, object_pairs_hook=unique_object)
    signal = finished["signal"]
    validate_signal(signal, context)
    previous = client.hget(f"rec:replay:resume:{replay_run_id}", field)
    if previous is None:
        _require_waiting(client, context)
        publish_signal(client, signal)
    elif previous != canonical(signal):
        raise ValueError("This boundary has a conflicting resume request")
    _wait_for_resume(client, signal)
    return {"status": "resumed", **context, **finished["result"]}


def poll_daily(client, schedule, s3, airflow_run):
    cutoff = None
    try:
        clock = schedule.clock(client)
        if not clock or clock["status"] != "waiting_daily_batch":
            return
        cutoff = client.hget(f"rec:clock:{schedule.run}", "boundary_time_utc")
        if not cutoff:
            logging.info("Producer is draining the last Kafka acknowledgements")
            return
        result = run_daily(client, schedule.run, cutoff, s3)
        logging.info("day_close=%s", canonical(result))
    except Exception as exc:
        # No resume on any failed check. Avoid a webhook storm on subsequent minute polls.
        key = f"rec:replay:daily_alerts:{schedule.run}"
        field = f"{cutoff}:{type(exc).__name__}"
        try:
            sent = client.hget(key, field)
        except Exception:
            sent = False
        if not sent:
            notify_failure(schedule.run, cutoff, airflow_run, exc)
            try:
                client.hsetnx(key, field, airflow_run)
            except Exception:
                logging.exception("Failed to record Discord receipt")
        raise


def notify_failure(run, cutoff, airflow_run, exc):
    url = Path("/run/backup-discord/url").read_text().strip()
    reason = str(exc) if type(exc) in (RuntimeError, ValueError, TimeoutError) else type(exc).__name__
    content = (f"🔴 [Airflow 일 배치] 재생 {run} / UTC 경계 {cutoff} / {reason[:250]}\n"
               f"replay_automation / {airflow_run} / close_day 로그 확인 필요")
    payload = {"content": content, "allowed_mentions": {"parse": []}}
    request = Request(url + "?wait=true", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "User-Agent": "team5-airflow/1.0"})
    try:
        with urlopen(request, timeout=15) as response:
            logging.info("day_close_discord_message_id=%s", json.load(response)["id"])
    except Exception:
        raise RuntimeError("Day-close Discord delivery failed") from None
