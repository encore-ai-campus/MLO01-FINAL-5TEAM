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

from botocore.exceptions import (
    ClientError, ConnectionClosedError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError,
)

from ml.retraining.steps import utc
from mlops.replay_clock import live_clock
from reco.replay_resume import (
    boundary_context, canonical, publish_signal, request_id, timestamp,
    unique_object, validate_signal,
)


POLL_SECONDS = 20
RETRY_SECONDS = 45
MAX_RETRIES = 2
WAIT_SECONDS = 3600


class TemporaryFailure(RuntimeError):
    """The same request may be reconciled after a transport or infrastructure failure."""


class DailyBlocked(RuntimeError):
    """This boundary already failed and requires operator review."""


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
    if response.returncode == 75 or (response.returncode == 255 and any(
            msg in response.stderr.lower() for msg in ("connection timed out", "connection refused",
                                                       "connection reset", "broken pipe", "no route to host"))):
        raise TemporaryFailure("VM #286 temporarily unavailable")
    if response.returncode:
        raise RuntimeError(f"VM #286 request failed (SSH exit {response.returncode})")
    return json.loads(response.stdout, object_pairs_hook=unique_object)


def _day_close(context, client, s3, state):
    run = context["replay_run_id"]
    cutoff = timestamp(context["boundary_time_utc"])
    day = (cutoff - timedelta(days=1)).date().isoformat()
    manifest_key = f"rec:day-close:{run}:manifest"
    existing = client.get(manifest_key)
    request = dict(context, attempt=state["attempt"], pin=state.get("pin"),
                   published=bool(existing and day in json.loads(existing, object_pairs_hook=unique_object)["days"]),
                   observed_job=state.get("observed_job", False))
    result = _ssh(request)
    if (result["run_id"], result["day"], result["boundary_id"]) != (run, day, context["boundary_id"]):
        raise ValueError("SSH response belongs to another day or replay")
    if (type(result["attempt"]) is not int or result["attempt"] != state["attempt"]
            or (state.get("job") and result["job"] != state["job"])):
        raise ValueError("Unexpected #286 Job or attempt")
    state.update(job=result["job"], stages=result.get("stages", {}))
    if result.get("observed_job"):
        state["observed_job"] = True
    if result["status"] == "waiting":
        return None
    pin = result.get("pin")
    if pin is not None:
        if (type(pin["delta_version"]) is not int or pin["delta_version"] < 0
                or not re.fullmatch("[a-f0-9]{64}", pin["completion_sha256"])
                or pin["silver"] != result["silver"] or (state.get("pin") and pin != state["pin"])):
            raise ValueError("Processing evidence or pinned Delta version changed")
        state["pin"] = pin
    raw = client.get(manifest_key)
    if result["status"] == "failed":
        # The publisher can have committed before its pod was lost. Never replay that write.
        if raw and day in json.loads(raw, object_pairs_hook=unique_object)["days"]:
            raise ValueError("Failed Job already published this day. Check its receipt")
        state["job_failed"] = True
        error = TemporaryFailure if result.get("transient") is True and pin else RuntimeError
        raise error(f"Day-close failed: {result['job']} {state['stages']}")
    if result["status"] != "complete" or not pin:
        raise ValueError("Expected a completed Job with processing evidence")
    if not raw:
        raise ValueError("Completed day-close Job has no publication manifest")
    published = json.loads(raw, object_pairs_hook=unique_object)
    version, quality = _publication(published, run, day, cutoff)
    if version != pin["delta_version"]:
        raise ValueError("Published Delta version differs from the processing evidence")
    _verify_quality(s3, quality, result, version)
    return {"day": day, "job": result["job"], "delta_version": version, "attempt": result["attempt"],
            "completion_sha256": pin["completion_sha256"], "retries": state.get("retries", 0),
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


def run_daily(client, replay_run_id, boundary_time_utc, s3, *, state=None):
    """Retry the same boundary safely, including a lost reply to the resume request."""
    context = _boundary(client, replay_run_id, boundary_time_utc)
    if context is None:
        return {"status": "waiting"}
    field = context["boundary_id"]
    if state is None:
        state = {"attempt": 1}
    if state.setdefault("boundary_id", field) != field:
        raise ValueError("Day boundary changed during processing")
    key = f"rec:replay:daily_results:{replay_run_id}"
    saved = client.hget(key, field)
    if saved is None:
        _require_waiting(client, context)
        result = _day_close(context, client, s3, state)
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


def _transient(exc):
    if isinstance(exc, ClientError):
        return exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") in (429, 500, 502, 503, 504)
    return isinstance(exc, (TemporaryFailure, subprocess.TimeoutExpired, ConnectionClosedError,
                            ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError))


def _event(run, cutoff, airflow_run, try_number, state, status, **details):
    event = dict(replay_run_id=run, boundary_time_utc=cutoff, day=state.get("day"),
                 boundary_id=state.get("boundary_id"), airflow_run_id=airflow_run,
                 airflow_try_number=try_number, job=state.get("job"), attempt=state["attempt"],
                 retries=state["retries"], delta_version=state.get("pin", {}).get("delta_version", state.get("delta_version")),
                 status=status, stages=state.get("stages", {}), **details)
    logging.info("day_close=%s", canonical(event))
    return event


def _alert(client, event):
    # A failed webhook must neither replace the original error nor suppress later delivery.
    run = event["replay_run_id"]
    key = f"rec:replay:daily_alerts:{run}"
    field = f"{event['boundary_time_utc']}:{event['attempt']}:{event['airflow_try_number']}"
    try:
        if client.hget(key, field):
            return
    except Exception:
        logging.warning("Could not read Discord receipt")
    try:
        notify_failure(event)
        client.hsetnx(key, field, event["airflow_run_id"])
    except Exception:
        logging.error("Day-close Discord delivery or receipt failed")


def _next_job(state):
    if not state.get("pin"):
        raise ValueError("Cannot retry a failed Job without its original Delta snapshot")
    state["attempt"] += 1
    for field in ("job", "observed_job", "job_failed", "stages"):
        state.pop(field, None)


def _wait_for_day(client, run, cutoff, s3, state, deadline, save, record):
    while True:
        if "retry_at" in state:
            time.sleep(max(0, state.pop("retry_at") - time.time()))
        if time.monotonic() >= deadline:
            raise TimeoutError("Day-close did not finish within one hour")
        if client.hget(f"rec:clock:{run}", "boundary_time_utc") != cutoff:
            raise ValueError("Producer changed the day boundary during processing")
        try:
            result = run_daily(client, run, cutoff, s3, state=state)
        except Exception as exc:
            if not _transient(exc) or state["retries"] >= MAX_RETRIES:
                raise
            record("failed", reason=type(exc).__name__, retry_after_seconds=RETRY_SECONDS)
            if state.get("job_failed"):
                _next_job(state)
            state["retries"] += 1
            # Commit the next attempt and its deadline together, before sleeping.
            state["retry_at"] = time.time() + RETRY_SECONDS
            save()
            continue
        if result["status"] == "resumed":
            # A worker may have died after freezing the verified result but before the ACK.
            state.update(job=result["job"], attempt=result.get("attempt", state["attempt"]),
                         retries=result.get("retries", state["retries"]), status="resumed",
                         delta_version=result["delta_version"])
            try:
                save()
            except Exception:
                # daily_results and the producer ACK already prove success.
                logging.warning("Could not update progress after confirmed resume")
            record("success", resume="resumed", quality_key=result["quality_key"])
            return result
        save()
        record("waiting")
        time.sleep(POLL_SECONDS)


def poll_daily(client, schedule, s3, airflow_run, try_number=1):
    """One active Airflow task owns the wait. A new minute tick cannot reset its retry budget."""
    run = schedule.run
    key = f"rec:replay:daily_progress:{run}"
    cutoff = None
    state = {"attempt": 1, "retries": 0}
    deadline = time.monotonic() + WAIT_SECONDS
    loaded = False

    def save():
        client.hset(key, cutoff, canonical(state))

    def record(status, **details):
        return _event(run, cutoff, airflow_run, try_number, state, status, **details)

    try:
        clock = schedule.clock(client)
        if not clock or clock["status"] != "waiting_daily_batch":
            return
        while not cutoff:
            cutoff = client.hget(f"rec:clock:{run}", "boundary_time_utc")
            if not cutoff:
                record("waiting", reason="draining Kafka acknowledgements")
                if time.monotonic() >= deadline:
                    raise TimeoutError("No UTC boundary received")
                time.sleep(POLL_SECONDS)
                if (schedule.clock(client) or {}).get("status") != "waiting_daily_batch":
                    raise ValueError("Producer left batch wait without a boundary")

        saved = client.hget(key, cutoff)
        if saved:
            previous = json.loads(saved, object_pairs_hook=unique_object)
            if (type(previous["retries"]) is not int or not 0 <= previous["retries"] <= MAX_RETRIES
                    or type(previous["attempt"]) is not int or not 1 <= previous["attempt"] <= 9999):
                raise ValueError("Invalid day-close retry state")
            state = previous
        loaded = True
        state["day"] = (timestamp(cutoff) - timedelta(days=1)).date().isoformat()
        blocked = state.get("blocked")
        if blocked:
            # Only clearing this specific failed task after inspection authorizes another try.
            if blocked["airflow_run_id"] != airflow_run or try_number <= blocked["airflow_try_number"]:
                _alert(client, blocked)
                record("blocked", failed_run=blocked["airflow_run_id"])
                raise DailyBlocked("Review the failed close_day task before retrying")
            if state.get("job_failed") and state.get("pin"):
                _next_job(state)
            del state["blocked"]
            save()
            record("operator_retry")

        return _wait_for_day(client, run, cutoff, s3, state, deadline, save, record)
    except DailyBlocked:
        raise
    except Exception as exc:
        reason = str(exc) if type(exc) in (ValueError, RuntimeError, TimeoutError, TemporaryFailure) else type(exc).__name__
        event = record("failed", reason=reason[:250], operator_review=True)
        if loaded:
            state["blocked"] = event
            try:
                save()
            except Exception:
                logging.error("Could not persist the failed day-close attempt")
        _alert(client, event)
        raise


def notify_failure(event):
    url = Path("/run/backup-discord/url").read_text().strip()
    content = (f"🔴 [Airflow 일 배치] 재생 {event['replay_run_id']} / UTC 날짜 {event['day']} / "
               f"시도 {event['attempt']} / 재시도 {event['retries']}회 / Delta {event['delta_version']}\n"
               f"{event['reason']}\nreplay_automation / {event['airflow_run_id']} / close_day 로그 확인 필요")
    payload = {"content": content, "allowed_mentions": {"parse": []}}
    request = Request(url + "?wait=true", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "User-Agent": "team5-airflow/1.0"})
    try:
        with urlopen(request, timeout=15) as response:
            logging.info("day_close_discord_message_id=%s", json.load(response)["id"])
    except Exception:
        raise RuntimeError("Day-close Discord delivery failed") from None
