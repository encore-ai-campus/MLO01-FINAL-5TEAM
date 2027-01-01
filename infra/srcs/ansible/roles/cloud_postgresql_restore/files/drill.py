"""Isolated PG18 recovery exercise. Run under the dedicated temporary systemd account."""

import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

BIN = Path("/usr/lib/postgresql/18/bin")
PORT = "55432"
LIMITS = {"max_connections", "max_worker_processes", "max_wal_senders",
          "max_prepared_xacts", "max_locks_per_xact"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def recovery_point(value):
    if not value:
        return None
    target = datetime.fromisoformat(value)
    require(target.utcoffset() is not None and target.timestamp() < time.time(),
            "Provide a past recovery point with an explicit UTC offset")
    return target


def select_backup(info, system, target):
    stanza, = info
    db = stanza["db"][-1]
    require(stanza["name"] == "team5" and str(db["system-id"]) == system and db["version"] == "18",
            "Wrong backup cluster or version")
    status = stanza["status"]
    require(status["code"] == 0 and not status["lock"]["backup"]["held"], "Backup unavailable or active")
    candidates = [item for item in stanza["backup"] if item["database"]["id"] == db["id"]
                  and not item.get("error") and (not target or item["timestamp"]["stop"] < target.timestamp())]
    require(candidates, "No completed backup before the requested recovery point")
    return max(candidates, key=lambda item: item["timestamp"]["stop"])


def run(args, seconds):
    return subprocess.check_output(args, text=True, timeout=seconds).strip()


def restore(base, directory, backup, target):
    capacity = shutil.disk_usage(directory)
    reserve = max(2 * 1024**3, capacity.total // 5)
    require(capacity.free > backup["info"]["size"] * 2 + reserve, "Insufficient scratch disk space")
    options = ["--type=immediate"] if not target else ["--type=time", "--target=" + target.isoformat()]
    run([*base, "--set=" + backup["label"], "--pg1-path=" + str(directory / "db"),
         "--tablespace-map-all=" + str(directory / "tablespaces"), "--spool-path=" + str(directory / "spool"),
         "--archive-mode=off", "--target-action=pause", *options, "restore"], 3600)


def control_settings(data, system):
    control = run([BIN / "pg_controldata", data], 15)
    require(re.search(r"(?m)^Database system identifier:\s+" + re.escape(system) + "$", control),
            "Restored database identifier does not match the live cluster")
    settings = dict(re.findall(r"(?m)^(max_\w+) setting:\s+(\d+)$", control))
    require(LIMITS <= settings.keys(), "Missing hot standby settings")
    return [f"{key.replace('xact', 'transaction')}={settings[key]}" for key in sorted(LIMITS)]


def configure(base, directory, system, target):
    data = directory / "db"
    settings = control_settings(data, system)
    require((data / "recovery.signal").is_file() and not (data / "standby.signal").exists(),
            "Expected standalone archive recovery")
    # Discard inherited ALTER SYSTEM settings, include files, streaming and Patroni callbacks.
    # The restore-only spool option must not reach archive-get.
    get = shlex.join([*base, "--pg1-path=" + str(data), "archive-get"]) + ' %f "%p"'
    settings += ["archive_mode=off", "listen_addresses=''", f"port={PORT}", "hot_standby=on",
                 "default_transaction_read_only=on", "recovery_target_action=pause", "wal_level=logical",
                 f"unix_socket_directories='{directory}'", f"restore_command='{get}'", "logging_collector=off"]
    if target:
        settings += [f"recovery_target_time='{target.isoformat()}'", "recovery_target_timeline='latest'"]
    else:
        settings += ["recovery_target='immediate'", "recovery_target_timeline='current'"]
    files = {"postgresql.auto.conf": "", "postgresql.conf": "\n".join(settings) + "\n",
             "pg_hba.conf": "local all postgres peer map=drill\n",
             "pg_ident.conf": f"drill {pwd.getpwuid(os.getuid()).pw_name} postgres\n"}
    for name, content in files.items():
        path = data / name
        require(not path.is_symlink(), "Unexpected link in restored PostgreSQL configuration")
        path.write_text(content, encoding="utf-8")


def sql(directory, db, query):
    return run([BIN / "psql", "-XAtw", "-v", "ON_ERROR_STOP=1", "-h", directory, "-p", PORT,
                "-U", "postgres", "-d", db, "-c", query], 30)


def verify(directory, target):
    state = """SELECT pg_is_in_recovery() AND pg_get_wal_replay_pause_state()='paused'
        AND current_setting('transaction_read_only')='on' AND current_setting('archive_mode')='off'
        AND current_setting('listen_addresses')=''"""
    for _ in range(300):
        if sql(directory, "postgres", state) == "t":
            break
        time.sleep(1)
    else:
        raise RuntimeError("Recovery did not pause at the requested target")
    marker = "recovery stopping " if target else "recovery stopping after reaching consistency"
    log = (directory / "postgres.log").read_text("utf-8", errors="replace")
    require(marker in log and "pausing at the end of recovery" in log, "Recovery target not confirmed")
    for name in ("airflow", "mlflow"):
        require(sql(directory, name, "SELECT current_database()") == name, f"Missing {name} database")
    query = """SELECT vector_dims('[1,2]'::public.vector)=2
        AND to_regclass('rec.item_neighbor') IS NOT NULL
        AND to_regclass('conversion.prediction') IS NOT NULL
        AND to_regclass('catalog.name_embedding') IS NOT NULL"""
    require(sql(directory, "team5_shop", query) == "t", "Missing team5_shop tables or pgvector")
    return sql(directory, "postgres", "SELECT pg_last_wal_replay_lsn()")


def exercise(directory, system, target):
    config = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "team5.conf"
    base = ["/usr/bin/pgbackrest", "--config=" + str(config), "--stanza=team5",
            "--lock-path=" + str(directory / "lock"), "--log-level-file=off"]
    info = json.loads(run([*base, "--output=json", "info"], 60))
    backup = select_backup(info, system, target)
    restore(base, directory, backup, target)
    configure(base, directory, system, target)
    ctl = [BIN / "pg_ctl", "-D", directory / "db", "-w"]
    try:
        run([*ctl, "-l", directory / "postgres.log", "-t", "300", "start"], 320)
        replay = verify(directory, target)
    finally:
        if (directory / "db/postmaster.pid").exists():
            run([*ctl, "-m", "fast", "-t", "60", "stop"], 75)
    return {"label": backup["label"], "target": target.isoformat() if target else "immediate", "replay_lsn": replay}


def main(system, point):
    require(pwd.getpwuid(os.getuid()).pw_name == "team5-drill", "Dedicated drill account required")
    target = recovery_point(point)
    os.environ["LC_ALL"] = "C"
    directory = Path(tempfile.mkdtemp(prefix="check-", dir="/var/lib/team5-pg-drill"))
    try:
        result = exercise(directory, system, target)
    finally:
        if not (directory / "db/postmaster.pid").exists():
            shutil.rmtree(directory)
    print(json.dumps(result))


if __name__ == "__main__":
    main(*sys.argv[1:])
