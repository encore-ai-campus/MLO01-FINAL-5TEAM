"""Check the persistent repository before passing its name to the EC2 role."""

import json
import re
import sys
from pathlib import Path


def repository(region):
    path = Path("environments/storage/pgbackrest.json")
    cfg = json.loads(path.read_text(encoding="utf8"))
    bucket = cfg["bucket"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket):
        raise SystemExit("Invalid pgBackRest bucket name")
    return {"bucket": bucket, "region": region}


if __name__ == "__main__":
    expected = repository(sys.argv[1])
    if json.load(sys.stdin) != expected:
        raise SystemExit("pgBackRest storage name or region mismatch")
    print(expected["bucket"])
