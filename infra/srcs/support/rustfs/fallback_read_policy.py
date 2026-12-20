"""Render a reviewed serving policy with exact fallback object keys, offline."""
import argparse
from copy import deepcopy
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re


ROOT = "arn:aws:s3:::team5-shop-test/fallback/"
SID = "ReadApprovedRunPopularity"
READ = {"Sid": SID, "Effect": "Allow", "Action": ["s3:GetObject"]}
DEFAULT_POLICY = Path(__file__).with_name("rec-model-serving-policy.json")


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
    return {popular, popular + ".sha256"}


def extend_daily_policy(current, run, start_date, end_date, revision=1):
    """Grant the two RustFS objects per UTC day. The online manifest is in Redis."""
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    if start.isoformat() != start_date or end.isoformat() != end_date:
        raise ValueError("Use UTC replay days in YYYY-MM-DD format")
    if not date(2019, 11, 1) <= start <= end < date.max:
        raise ValueError("Expected ordered replay days from 2019-11-01 with a next-day cutoff")
    if type(revision) is not int or revision < 1:
        raise ValueError("Revision must be a positive integer")
    # Match day-close/run.py: the list for D is stamped at midnight on D + 1.
    versions = (
        f"pop-{start + timedelta(days=offset):%Y%m%d}T000000Z-r{revision}"
        for offset in range(1, (end - start).days + 2)
    )
    return extend_policy(current, run, versions, include_manifest=False)


def extend_policy(current, run, versions, *, include_manifest=True):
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
    if include_manifest:
        keys.add(run_prefix(run) + "manifest.json")
    for version in versions:
        keys.update(object_keys(run, version))
    statement["Resource"] = sorted(keys)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY,
                        help="Reviewed policy JSON (default: repository serving policy)")
    parser.add_argument("--run", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--version", action="append", help="Standalone publication with RustFS manifest")
    mode.add_argument("--start-date", help="First UTC replay day, inclusive (YYYY-MM-DD)")
    parser.add_argument("--end-date", help="Last UTC replay day, inclusive (YYYY-MM-DD)")
    parser.add_argument("--revision", type=int, help="Day-close revision for this range (default: 1)")
    args = parser.parse_args()
    if args.version and (args.end_date is not None or args.revision is not None):
        parser.error("--end-date and --revision require --start-date")
    if args.start_date is not None and args.end_date is None:
        parser.error("--start-date requires --end-date")
    try:
        base = json.loads(args.policy.read_text(encoding="utf-8-sig"))
        if args.version:
            result = extend_policy(base, args.run, args.version)
        else:
            result = extend_daily_policy(base, args.run, args.start_date, args.end_date,
                                         1 if args.revision is None else args.revision)
        print(json.dumps(result, indent=2))
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
