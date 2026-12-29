"""Run as postgres on each cloud member. Only the live leader may request a switchover."""

import fcntl
import json
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

LOCAL = "http://127.0.0.1:8008"
HTTP = build_opener(ProxyHandler({}))
STATE = Path("state.json")
LOCK = Path("/run/postgresql/team5-role.lock")
SQL = """
SELECT json_build_object(
 'safe', NOT pg_is_in_recovery() AND NOT EXISTS (SELECT FROM pg_stat_progress_basebackup)
         AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE application_name ILIKE 'pgbackrest%'),
 'archiving', current_setting('archive_mode') = 'on' AND
              (SELECT last_archived_time IS NOT NULL AND
               (last_failed_time IS NULL OR last_archived_time > last_failed_time) FROM pg_stat_archiver),
 'ready', (SELECT json_object_agg(application_name, client_addr)
           FROM pg_stat_replication WHERE state='streaming' AND sync_state IN ('quorum','sync')
           AND replay_lsn >= pg_current_wal_flush_lsn()))
"""


def read(url):
    with HTTP.open(url, timeout=4) as response:
        return json.load(response)


def command(args):
    return json.loads(subprocess.check_output(args, timeout=15, text=True))


def backup_ready(system):
    info, = command(["pgbackrest", "--config=/etc/pgbackrest/team5.conf", "--stanza=team5", "--output=json", "info"])
    status = info["status"]
    if status["code"] != 0 or status["lock"]["backup"]["held"]:
        return False
    db = info["db"][-1]
    return str(db["system-id"]) == str(system) and any(
        item["database"]["id"] == db["id"] and item["type"] == "full" and not item.get("error")
        for item in info["backup"]
    )


def synced(policy):
    result = command(["/usr/lib/postgresql/18/bin/psql", "-XAtw", "-v", "ON_ERROR_STOP=1",
                      "-h", "/var/run/postgresql", "-p", "5432", "-d", "postgres", "-c", SQL])
    target = policy["preferred"]
    if not result["safe"] or (result["ready"] or {}).get(target) != policy["members"][target]:
        return False
    if policy["backup"] or Path("/etc/pgbackrest/team5.conf").exists():
        return result["archiving"] and backup_ready(policy["system"])
    return True


def healthy(cluster, policy):
    rows = cluster["members"]
    if cluster.get("pause") or cluster.get("scheduled_switchover") or len(rows) != len(policy["members"]):
        return False
    if {row["name"]: row["host"] for row in rows} != policy["members"]:
        return False
    if [row["name"] for row in rows if row["role"] == "leader"] != [policy["node"]]:
        return False
    return all(r["state"] in ("running", "streaming") and not r.get("pending_restart")
               and not r.get("scheduled_restart") for r in rows)


def identity(policy, primary, replica):
    for data, name in ((primary, policy["node"]), (replica, policy["preferred"])):
        if data["patroni"]["name"] != name or str(data["database_system_identifier"]) != str(policy["system"]):
            return None
        if data.get("pause") or data.get("pending_restart") or data.get("scheduled_restart"):
            return None
    if replica.get("tags", {}).get("nofailover") or replica.get("tags", {}).get("failover_priority", 1) <= 0:
        return None
    if primary["role"] != "primary" or replica["role"] != "replica" or not replica.get("quorum_standby"):
        return None
    if primary["timeline"] != replica["timeline"] or replica["replication_state"] != "streaming":
        return None
    return [policy["node"], policy["preferred"], primary["timeline"],
            primary["postmaster_start_time"], replica["postmaster_start_time"]]


def probe(policy):
    if policy["node"] == policy["preferred"]:
        return None
    try:
        primary = read(LOCAL + "/primary")
    except HTTPError as exc:
        if exc.code == 503:
            return None
        raise
    if not healthy(read(LOCAL + "/cluster"), policy):
        return None
    address = policy["members"][policy["preferred"]]
    replica = read(f"http://{address}:8008/replica")
    key = identity(policy, primary, replica)
    return key if key and synced(policy) else None


def save(data):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(STATE)


def switch(policy):
    body = json.dumps({"leader": policy["node"], "candidate": policy["preferred"]}).encode()
    request = Request(LOCAL + "/switchover", data=body, headers={"Content-Type": "application/json"})
    with HTTP.open(request, timeout=75) as response:
        if response.status != 200:
            raise RuntimeError("Patroni did not confirm switchover")
    print("Patroni confirmed switchover to", policy["preferred"])


def evaluate(policy, now):
    previous = json.loads(STATE.read_text("utf-8")) if STATE.exists() else {}
    if now < previous.get("retry_after", 0):
        return
    # A failed observation (including a network or backup error) breaks the stability window.
    STATE.unlink(missing_ok=True)
    key = probe(policy)
    if not key:
        return
    continuous = previous.get("key") == key and 0 <= now - previous["last"] <= 90
    since = previous["since"] if continuous else now
    if now - since < policy["stable"]:
        save({"key": key, "since": since, "last": now})
        return
    with LOCK.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if probe(policy) == key:
            save({"retry_after": now + policy["cooldown"]})
            switch(policy)


if __name__ == "__main__":
    evaluate(json.loads(Path("/etc/team5-pg-failback.json").read_text("utf-8")), time.time())
