"""Inspect the existing VM cluster as root. Only emit a summary, never credentials or command output."""

import hashlib
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
from pathlib import Path

CONFIG = Path("/etc/pgbackrest/team5.conf")
VERSION = "2.60.1-1.pgdg24.04+1"
TIMER = "team5-pg-backup.timer"
AS_PG = ["runuser", "-u", "postgres", "--"]
SQL = """
SELECT json_build_object(
    'system_id', (pg_control_system()).system_identifier::text, 'primary', NOT pg_is_in_recovery(),
    'pgdata', current_setting('data_directory'), 'mode', current_setting('archive_mode'),
    'command', current_setting('archive_command'), 'library', current_setting('archive_library'),
    'other_pending', EXISTS (SELECT FROM pg_settings WHERE pending_restart AND name <> 'archive_mode'),
    'wal_ok', last_archived_time IS NOT NULL AND (last_failed_time IS NULL OR last_failed_time < last_archived_time)
) FROM pg_stat_archiver
"""


def read(argv, allowed=(0,)):
    result = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    if result.returncode not in allowed:
        raise ValueError(f"Failed {argv[0]} ({result.returncode}). Check the local service or repository.")
    return result.stdout.strip()


def installed():
    package = read(["dpkg-query", "-W", "-f=${Status} ${Version}", "pgbackrest"], (0, 1))
    if not package and not os.path.lexists("/usr/bin/pgbackrest"):
        return False
    if package != "install ok installed " + VERSION or read(["/usr/bin/pgbackrest", "version"]) != "pgBackRest 2.60.1":
        raise ValueError("Unexpected pgBackRest installation. Review the package instead of replacing it.")
    return True


def check_config(path, digest):
    if os.path.lexists(path.parent):
        parent = path.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
            raise ValueError("Unsafe pgBackRest directory")
    if not os.path.lexists(path):
        return False
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o640:
        raise ValueError("Unsafe pgBackRest configuration")
    if info.st_uid != 0 or info.st_gid != pwd.getpwnam("postgres").pw_gid:
        raise ValueError("Unexpected pgBackRest configuration owner")
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Existing pgBackRest configuration differs. Review the VM Vault and repository first.")
    return True


def history(entries, system_id, encrypted):
    if not entries:
        return "empty"
    if len(entries) != 1 or entries[0]["name"] != "team5":
        raise ValueError("Unexpected stanzas in repository")
    entry = entries[0]
    status = entry["status"]
    if status["code"] not in (0, 2) or status.get("lock", {}).get("backup", {}).get("held"):
        raise ValueError("Repository is busy or unhealthy")
    db = entry["db"][-1]
    cipher = "aes-256-cbc" if encrypted else "none"
    if str(db["system-id"]) != system_id or entry.get("cipher") != cipher:
        raise ValueError("Repository identity or encryption mismatch")
    if status["code"] == 2 and not entry["backup"]:
        return "initialized"
    if status["code"] == 0 and any(
        b["database"]["id"] == db["id"] and b["type"] == "full" and not b.get("error") for b in entry["backup"]
    ):
        return "full"
    raise ValueError("Review backup history before continuing")


def repository(path, system_id, encrypted):
    base = AS_PG + ["/usr/bin/pgbackrest", "--config=" + str(path), "--log-level-file=off", "--log-level-console=error"]
    listing = read(base + ["repo-ls"]).splitlines()
    if not listing:
        return "empty"
    if sorted(listing) != ["archive", "backup"]:
        raise ValueError("Unexpected contents in the VM repository")
    info = json.loads(read(base + ["--output=json", "info"]))
    if not info:
        raise ValueError("Missing stanza metadata")
    return history(info, system_id, encrypted)


def check_wal(db, expected):
    if db["other_pending"] or db["mode"] not in ("off", "on") or db["library"]:
        raise ValueError("Review pending changes or existing archive settings")
    if db["command"] != expected and not (db["mode"] == "off" and db["command"] in ("", "(disabled)")):
        raise ValueError("Refusing to replace another WAL archive command")


def inspect(options):
    db = json.loads(read(AS_PG + [
        "/usr/lib/postgresql/18/bin/psql", "-XAtw", "-h", "/var/run/postgresql", "-p", "5432",
        "-d", "dbname=postgres options='-c default_transaction_read_only=on -c statement_timeout=10000'", "-c", SQL,
    ]))
    if db.pop("pgdata") != options["data_dir"]:
        raise ValueError("Unexpected PostgreSQL data directory")
    check_wal(db, options["archive_command"])
    del db["command"], db["library"], db["other_pending"]
    db["installed"] = installed()
    db["configured"] = check_config(CONFIG, options["digest"])
    db["repository"] = "unconfigured"
    if db["configured"]:
        if not db["installed"]:
            raise ValueError("Configuration exists but pgBackRest is missing")
        db["repository"] = repository(CONFIG, db["system_id"], options["encrypted"])
    db["timer"] = read(["systemctl", "is-active", TIMER], (0, 3, 4))
    db["timer_enabled"] = read(["systemctl", "is-enabled", TIMER], (0, 1, 3, 4)) == "enabled"
    db["db_free_mib"] = shutil.disk_usage(options["data_dir"]).free // (1024 ** 2)
    return db


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin)
        if "candidate" in request:
            print(repository(request["candidate"], request["system_id"], request["encrypted"]))
        else:
            print(json.dumps(inspect(request)))
    except (OSError, subprocess.SubprocessError, LookupError, TypeError, ValueError) as exc:
        sys.exit(str(exc) if type(exc) is ValueError else "VM backup probe failed: " + type(exc).__name__)
