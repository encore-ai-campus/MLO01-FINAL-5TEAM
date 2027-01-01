"""Read-only checks before preparing or verifying the cloud worker's root disk."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

CONFIG = Path("/etc/exports.d/team5-cloud-storage.exports")


def inspect_path(path, device, mounts):
    if path.is_symlink() or str(path) in mounts:
        raise ValueError(f"Refusing a symlink or separate mount at {path}")
    if not path.exists():
        return None
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
        raise ValueError(f"Expected a directory on the root disk at {path}")
    return info


def check_directory(directory, root_device, mounts, allowed):
    path = Path(directory["path"])
    info = inspect_path(path, root_device, mounts)
    if not info:
        return False
    if allowed is not None and any(str(child) not in allowed for child in path.iterdir()):
        raise ValueError(f"Refusing to export unowned data at {path}")
    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
            directory["uid"], directory["gid"], int(directory["mode"], 8)):
        raise ValueError(f"Review existing permissions at {path} before continuing")
    return True


def related(path):
    return path in ("/", "/srv", "/srv/nfs") or path.startswith("/srv/nfs/")


def check_exports(expected):
    if CONFIG.is_symlink() or CONFIG.parent.is_symlink():
        raise ValueError("Refusing linked NFS configuration")
    for path in [Path("/etc/exports"), *CONFIG.parent.glob("*.exports")]:
        if not path.exists() or path == CONFIG:
            continue
        for line in path.read_text().splitlines():
            if line.strip() and related(line.split()[0].rstrip("/") or "/"):
                raise ValueError(f"Review overlapping NFS exports in {path}")
    if not CONFIG.exists():
        return False
    if not CONFIG.is_file() or CONFIG.read_text().strip() != expected.strip():
        raise ValueError("Existing NFS exports differ from the selected cloud workers")
    return True


def needs_reload(expected, output):
    allowed = {(line.split()[0], client.split("(")[0])
               for line in expected.splitlines() for client in line.split()[1:]}
    active = set()
    for line in output.splitlines():
        if not line.strip() or not related(line.split()[0]):
            continue
        path, *clients = line.split()
        for client in clients:
            host, _, flags = client.partition("(")
            options = set(flags.rstrip(")").split(","))
            if not {"rw", "sync", "subtree_check", "root_squash"} <= options or "no_root_squash" in options:
                raise ValueError("Check active cloud NFS export flags")
            active.add((path, host))
    if active - allowed:
        raise ValueError("Unexpected active NFS export path or client")
    return active != allowed


def check_active(expected, output):
    if needs_reload(expected, output):
        raise ValueError("Expected exactly the four cloud workers on each NFS export")


def active_exports():
    # Ubuntu exportfs -s omits positive subtree_check. Read the full active export table.
    table = Path("/var/lib/nfs/etab")
    if table.is_file():
        return table.read_text(encoding="utf-8")
    return subprocess.check_output(["exportfs", "-s"], text=True, timeout=15)


def inspect(plan, verify):
    mounts = {line.split()[4] for line in Path("/proc/self/mountinfo").read_text().splitlines()}
    device = os.stat("/").st_dev
    inspect_path(Path("/srv"), device, mounts)
    managed = check_exports(plan["exports"])
    # A stopped initial run may have prepared part of the empty directory tree.
    allowed = None if managed else {d["path"] for d in plan["directories"]}
    missing = [d for d in plan["directories"] if not check_directory(d, device, mounts, allowed)]
    if verify:
        if missing or not managed:
            raise ValueError("Incomplete NFS directories or export configuration")
        check_active(plan["exports"], active_exports())
    return missing


if __name__ == "__main__":
    try:
        data = json.load(sys.stdin)
        if sys.argv[1] == "needs-reload":
            print(json.dumps(needs_reload(data["exports"], active_exports())))
        else:
            print(json.dumps(inspect(data, sys.argv[1] == "verify")))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
