"""Summarize one CD run without copying probe payloads or touching the success ledger."""
from datetime import datetime, timedelta, timezone
import json
import os
import re

from notify_cd import OUT, audit_rows, metadata

KST = timezone(timedelta(hours=9))


def kst(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            return stamp.astimezone(KST).isoformat(timespec="seconds")
    except (ValueError, AttributeError, OverflowError, TypeError):
        pass
    return None


def outcome(kinds, complete, unsafe):
    if unsafe or "manual-recovery" in kinds:
        return "review"
    if "restored" in kinds:
        return "restored"
    if "service-held" in kinds:
        return "held"
    if complete and "verified-suspended" in kinds:
        return "suspended"
    if complete and "verified" in kinds:
        return "deployed" if "started" in kinds else "unchanged"
    if kinds & {"started", "verified", "verification-failed", "staging-suspended"}:
        return "review"
    return "not-deployed"


def service(rows, complete, unsafe):
    last = {r["event"]: r for r in rows}
    status = outcome(set(last), complete, unsafe)
    times = {}
    for event, key in (("started", "started"), ("verified", "verified"), ("restored", "restored"),
                       ("verification-failed", "failed"), ("verified-suspended", "suspended"),
                       ("service-held", "held"), ("manual-recovery", "review")):
        if event in last:
            times[key] = kst(last[event].get("time"))
    # Per-service checks can finish long before batch confirmation.
    for key, check, revision in (("verified", "service-checked", "gitops"),
                                 ("restored", "recovery-checked", "revision")):
        if key in last and check in last and last[check].get("gitops") == last[key].get(revision):
            times[key] = kst(last[check].get("time")) or times[key]
    return {"status": status, "times_kst": times}


def summarize(plan, events, build, recorded, incomplete=False):
    commit = plan.get("commit", "")
    if not re.fullmatch("[0-9]{1,12}", build) or not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("Invalid release identity")
    names = set(plan.get("applications", {})) | set(plan.get("suspended_operator") or {})
    kinds = {row["event"] for row in events}
    unsafe = incomplete or "lock-retained" in kinds or any(
        r["event"] == "manual-recovery" and r.get("app") == "batch" for r in events)
    complete = bool(recorded and events and events[-1]["event"] == "release-complete"
                    and not kinds.intersection({"error", "failed", "manual-recovery"}) and not unsafe)
    rows = {name: service([r for r in events if r.get("app") == name], complete, unsafe)
            for name in sorted(names) if re.fullmatch("[a-z0-9-]{1,63}", name)}
    return dict(build=build, commit=commit, services=rows)


def main():
    events, incomplete = audit_rows(OUT / "deployment.jsonl")
    plan = metadata(OUT / "plan.json")
    recorded = os.environ["CD_NOTICE_ROLLOUT_OK"] == "true" and (OUT / "cd-success.json").is_file()
    report = summarize(plan, events, os.environ["BUILD_NUMBER"], recorded, incomplete)
    (OUT / "service-results.json").write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf8")


if __name__ == "__main__":
    main()
