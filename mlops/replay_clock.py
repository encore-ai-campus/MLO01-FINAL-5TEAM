"""Explicit replay settings shared by daily close and retraining."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re

from ml.retraining.steps import load_targets, utc


@dataclass(frozen=True)
class ReplaySchedule:
    run: str
    first: datetime
    interval: timedelta

    @classmethod
    def from_env(cls, env):
        run = env.get("REPLAY_RUN_ID", "")
        first = env.get("REPLAY_FIRST_CUTOFF_UTC", "")
        hours = env.get("REPLAY_INTERVAL_HOURS", "")
        if not re.fullmatch("[a-z0-9-]{1,63}", run) or not first or not re.fullmatch("[1-9][0-9]*", hours):
            raise ValueError("Set REPLAY_RUN_ID, REPLAY_FIRST_CUTOFF_UTC and REPLAY_INTERVAL_HOURS")
        minimum = load_targets()["T-RET-07"]["demo_replay_hours"]
        if int(hours) < minimum:
            raise ValueError(f"ML scheduled cutoffs require at least {minimum} replay hours")
        return cls(run, utc(first), timedelta(hours=int(hours)))

    def clock(self, client):
        return live_clock(client, self.run)


def live_clock(client, run):
    current = client.hgetall("rec:clock:current")
    if current.get("replay_run_id") != run or current.get("status") not in (
            "replaying", "waiting_daily_batch"):
        return None
    # An abandoned hash is not a live producer. Its Redis lease is renewed with the heartbeat.
    if not client.exists("rec:clock:writer"):
        raise RuntimeError("Replay clock has no active writer")
    age = datetime.now(timezone.utc) - utc(current["updated_at_utc"])
    if not timedelta(seconds=-30) <= age <= timedelta(minutes=1):
        raise RuntimeError("Stale replay clock")
    return current


TRAINING_DAG = "common_model_retraining"


def _pending(client, schedule):
    clock = schedule.clock(client)
    if not clock or clock["status"] != "replaying":
        return
    now = utc(clock["replay_time_utc"])
    key = f"rec:replay:training:{schedule.run}"
    records = client.hgetall(key)
    due = schedule.first
    while due <= now:
        cutoff = due.isoformat().replace("+00:00", "Z")
        reservation = json.loads(records.get(cutoff, "{}"))
        if not reservation.get("confirmed"):
            yield key, cutoff, reservation
        due += schedule.interval


def _training_active(ti):
    return ti.get_dr_count(dag_id=TRAINING_DAG, states=["queued", "running"]) > 0


def due_now(client, schedule, ti=None):
    if next(_pending(client, schedule), None) is None:
        return False
    # Avoid scheduling a full ML pod every minute while the previous training run is active.
    return ti is None or not _training_active(ti)
