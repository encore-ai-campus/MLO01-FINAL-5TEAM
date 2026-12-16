"""Rebuild an empty replay DB 0 after a restart at an approved offline boundary."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, "/opt/data06")

from delta.tables import DeltaTable
from redis.exceptions import ConnectionError, TimeoutError

import recover_redis
from redis_connection import connect_redis
from redis_recovery_ready import READY_KEY, compare, validate_manifest, verify_and_publish
from session_lifecycle import cleanup_sessions


def approved_plan(path):
    plan = json.loads(path.read_text(encoding="utf-8"))
    approval = plan["approval"]
    validate_manifest(approval)
    run = approval["replay_run_id"]
    if (approval["db"] != 0 or not run or not re.fullmatch(r"[a-z0-9-]+", run)
            or approval["run_id"] != run or not approval["expected"]):
        raise ValueError("An external expected snapshot for a nonempty replay is required")
    return plan


def scheduling_window(plan):
    """Only authorize a scheduled rebuild for the deployed replay and approved window."""
    approval = plan["approval"]
    if (approval["replay_run_id"], plan["behavior_topic"], plan["refined_topic"]) != (
        os.environ["RUN_ID"], os.environ["ACTION_TOPIC"], os.environ["REFINED_TOPIC"]
    ):
        return False
    until = datetime.fromisoformat(plan["valid_until_utc"].replace("Z", "+00:00"))
    if until.utcoffset() is None:
        raise ValueError("The recovery window requires an explicit time zone")
    return datetime.now(timezone.utc) < until


def scheduled_probe(plan):
    if not scheduling_window(plan):
        print("Skipping DB 0 recovery outside the approved deployment or time window", flush=True)
        return 10
    try:
        with connect_redis(db=0) as client:
            current = client.info("server")["run_id"]
            if current == plan["approval"]["redis_server_run_id"]:
                print("Waiting for Redis to start a new process", flush=True)
                return 10
            if client.dbsize():
                print("Skipping DB 0 recovery because DB 0 contains keys", flush=True)
                return 10
    except (ConnectionError, TimeoutError):
        print("Waiting for Redis to accept connections", flush=True)
        return 10
    print("Approved restart detected with an empty DB 0", flush=True)
    return 0


def pinned_versions(spark, root, versions):
    for table, version in versions.items():
        location = str(recover_redis.action_table(root, table))
        if DeltaTable.forPath(spark, location).history(1).first()["version"] != version:
            raise RuntimeError("Delta has moved past the approved recovery versions")


def wait_for_empty_restart(client, source, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            identity = client.info("server")["run_id"]
            if identity != source:
                if client.dbsize() != 0:
                    raise RuntimeError("Automatic rebuild requires an empty DB 0")
                return identity
        except (ConnectionError, TimeoutError):
            pass
        time.sleep(0.5)
    raise RuntimeError("Timed out waiting for a new Redis process")


def rebuild(plan, receipt, timeout):
    approval = plan["approval"]
    run = approval["replay_run_id"]
    replay_time = datetime.fromisoformat(plan["replay_time"].replace("Z", "+00:00"))
    if replay_time.utcoffset() is None:
        raise ValueError("The approved replay time requires an explicit time zone")
    if plan["session_safety_ttl_seconds"] < 3600:
        raise ValueError("Replay reconstruction requires at least one hour of safety TTL")
    root = Path("/state/split") / run
    args = argparse.Namespace(
        run_id=run, recover_redis=receipt, redis_url=None,
        behavior_topic=plan["behavior_topic"], refined_topic=plan["refined_topic"],
        behavior_boundary=json.dumps(approval["behavior_boundary"]),
        boundary=json.dumps(plan["refined_boundary"]), replay_time=plan["replay_time"],
        session_safety_ttl_seconds=plan["session_safety_ttl_seconds"],
        replay_speed=None, interest_manifest=plan.get("interest_manifest"),
        batch_manifest=plan.get("batch_manifest"), batch_history=None,
        feature_definition_version=plan.get("feature_definition_version", "1"),
        prediction_topic=None,
    )
    if receipt.exists():
        raise ValueError("Use a fresh receipt file for this recovery")
    with connect_redis(db=0) as client:
        identity = wait_for_empty_restart(client, approval["redis_server_run_id"], timeout)
        started = time.monotonic()
        spark = recover_redis.spark_session("redis-db0-automatic-recovery")
        try:
            pinned_versions(spark, root, approval["delta_versions"])
            if client.info("server")["run_id"] != identity or client.dbsize():
                raise RuntimeError("Redis changed while checking the recovery inputs")
            recover_redis.restore(spark, args, root)
            for boundary in plan.get("cleanup_boundaries", []):
                cleanup_sessions(client, run, boundary)
            pinned_versions(spark, root, approval["delta_versions"])
        finally:
            spark.stop()
        if client.info("server")["run_id"] != identity:
            raise RuntimeError("Redis restarted again during DB 0 reconstruction")
        expected = approval["expected"]
        actual = set(client.scan_iter("rec:feat:*")) | set(client.scan_iter("data06:*:user:*"))
        if actual != set(expected) or compare(client, expected)["differences"]:
            raise RuntimeError("Rebuilt DB 0 differs from the independent expected state")
        if client.exists(READY_KEY):
            raise RuntimeError("Another process marked DB 0 ready during reconstruction")
        clock = {
            "replay_run_id": run,
            "replay_time_utc": replay_time.astimezone(timezone.utc).isoformat(),
            "status": "operator_paused",
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        clocks = {f"rec:clock:{run}": clock, "rec:clock:current": {**clock, "last_run_id": run}}
        with client.pipeline(transaction=True) as pipe:
            for key, values in clocks.items():
                pipe.hset(key, mapping=values)
            pipe.execute()
        expected = {**expected, **{key: {"type": "hash", "value": values} for key, values in clocks.items()}}
        manifest = {**approval, "redis_server_run_id": identity, "expected": expected}
        result = verify_and_publish(client, manifest)
        if not result["ready"]:
            raise RuntimeError("Could not publish the verified DB 0 recovery marker")
        print("AUTOMATIC_DB0_RECOVERY " + json.dumps({
            "run_id": run,
            "verified_keys": result["matched"],
            "recovery_seconds": round(time.monotonic() - started, 3),
        }), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--wait-seconds", type=float, default=90)
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--probe", action="store_true")
    options = parser.parse_args()
    plan = approved_plan(options.plan)
    if options.probe:
        sys.exit(scheduled_probe(plan))
    if options.receipt is None:
        parser.error("--receipt is required for reconstruction")
    if options.scheduled and not scheduling_window(plan):
        sys.exit("The approved scheduled recovery window has closed")
    rebuild(plan, options.receipt, options.wait_seconds)
