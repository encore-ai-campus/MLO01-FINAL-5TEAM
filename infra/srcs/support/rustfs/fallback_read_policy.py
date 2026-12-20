"""Render a reviewed serving policy with exact fallback object keys, offline."""
import argparse
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import re


ROOT = "arn:aws:s3:::team5-shop-test/fallback/"
SID = "ReadApprovedRunPopularity"
READ = {"Sid": SID, "Effect": "Allow", "Action": ["s3:GetObject"]}


def run_prefix(run):
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", run) or run in {"base", "current"}:
        raise ValueError("Invalid or reserved replay run")
    return ROOT + run + "/"


def object_keys(run, version):
    match = re.fullmatch(r"pop-([0-9]{8})T000000Z-r[1-9][0-9]*", version)
    if not match:
        raise ValueError("Expected a published UTC midnight list version")
    datetime.strptime(match[1], "%Y%m%d")
    prefix = run_prefix(run)
    popular = prefix + version + "/popular.json"
    return {prefix + "manifest.json", popular, popular + ".sha256"}


def extend_policy(current, run, versions):
    if not versions:
        raise ValueError("At least one approved list version is required")
    if not isinstance(current, dict) or not isinstance(current.get("Statement"), list):
        raise ValueError("Expected a policy with a Statement array")
    if not all(isinstance(s, dict) for s in current["Statement"]):
        raise ValueError("Expected policy statements to be objects")
    result = deepcopy(current)
    statements = result["Statement"]
    existing = [s for s in statements if s.get("Sid") == SID]
    if len(existing) > 1:
        raise ValueError("Duplicate managed Sid")
    if existing:
        statement = existing[0]
        resources = statement.get("Resource")
        if not isinstance(resources, list) or statement != {**READ, "Resource": resources}:
            raise ValueError("Unexpected managed statement, review manually")
        # Do not silently keep a broad grant in the statement we manage.
        for key in resources:
            if not isinstance(key, str) or not key.startswith(ROOT):
                raise ValueError("Unexpected fallback resource")
            parts = key[len(ROOT):].split("/")
            if key == run_prefix(parts[0]) + "manifest.json":
                continue
            if len(parts) != 3 or key not in object_keys(parts[0], parts[1]):
                raise ValueError("Unexpected fallback object key")
    else:
        statement = {**READ, "Resource": []}
        statements.append(statement)
    keys = set(statement["Resource"])
    for version in versions:
        keys.update(object_keys(run, version))
    statement["Resource"] = sorted(keys)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--version", action="append", required=True)
    args = parser.parse_args()
    try:
        base = json.loads(args.policy.read_text(encoding="utf-8-sig"))
        print(json.dumps(extend_policy(base, args.run, args.version), indent=2))
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))
