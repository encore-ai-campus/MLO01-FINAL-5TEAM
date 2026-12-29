"""Pass temporary per-share markers across workers using the actual application identities."""

import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def mounted(source):
    target = tempfile.mkdtemp(prefix="team5-cloud-nfs-")
    try:
        subprocess.run(["mount", "-t", "nfs", "-o", "nfsvers=4.1,hard,retry=0,nosuid,nodev,noexec", source, target],
                       check=True, timeout=30)
        try:
            yield Path(target)
        finally:
            subprocess.run(["umount", target], check=True, timeout=20)
    finally:
        # Never recursively remove a mount point, even when unmounting failed.
        os.rmdir(target)


def check(source, share, marker, index):
    with mounted(source) as root:
        path = root / Path(marker).name
        subprocess.run([sys.executable, "-I", "-c", PROBE, str(path), str(index)],
                       user=share["uid"], group=share["gid"], extra_groups=[], check=True, timeout=20)


PROBE = """
import os, sys
with os.fdopen(os.open(sys.argv[1], os.O_RDWR | os.O_NOFOLLOW), 'r+b') as f:
    data = f.read()
    if data != b'x' * int(sys.argv[2]):
        sys.exit('The previous worker write is not visible')
    f.write(b'x')
    f.flush()
    os.fsync(f.fileno())
"""


if __name__ == "__main__":
    try:
        data = json.load(sys.stdin)
        for share, marker in zip(data["shares"], data["markers"], strict=True):
            check(data["server"] + ":/srv/nfs/" + share["name"], share, marker, data["index"])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
