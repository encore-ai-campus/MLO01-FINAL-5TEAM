"""Explicit cleanup beyond normal trial ownership. Invoked under infra.sh's flock."""

import argparse
import os
import subprocess
from pathlib import Path

from scripts import ebs, retire_stack
from scripts.doctor import REGION, QueryError, aws, settings
from scripts.local_state import (
    ROOT,
    STACKS,
    active,
    ensure_account,
    managed,
    read_trial,
    save_trial,
    state_file,
    state_version,
)
from scripts.trial import require, run_stack, teardown_steps

ALIASES = {"s3": "storage", "iam": "identity"}
DEPENDENTS = {
    "identity": {"cloud"},
    "oidc": {"cloud", "identity"},
    "storage": {"cloud", "identity", "oidc"},
}
ORDER = ("cloud", "hybrid", "bastion", "network", "ebs", "identity", "oidc", "storage")


def targets(mode, live):
    if mode == "all":
        return [stack for stack in ORDER if stack == "ebs" or stack in live]
    if mode == "ebs":
        return [mode]
    users = DEPENDENTS[mode] & live
    require(
        not users, f"{mode} still in use by {sorted(users)}. Retire consumers first."
    )
    return [mode] if mode in live else []


def _owners(versions):
    owners = {}
    for mode in ("cloud", "hybrid"):
        path = ROOT / "trials" / f"{mode}.json"
        for stack, digest in read_trial(path).items():
            require(
                stack in (mode, "bastion", "network") and stack not in owners,
                "Conflicting trial ownership: " + stack,
            )
            require(
                digest and versions.get(stack) == digest,
                "Trial state changed outside launcher: " + stack,
            )
            owners[stack] = path
    return owners


def _workload(stack, version, owner):
    require(version == state_version(stack), "Concurrent change: " + stack)
    run_stack("destroy", stack)
    require(
        state_file(stack).exists() and not active(stack),
        "Incomplete teardown: " + stack,
    )
    if owner:
        trial = read_trial(owner)
        require(trial.pop(stack, None) == version, "Trial changed: " + stack)
        save_trial(owner, trial)


def _selection(mode, versions, owners):
    if mode == "cloud-all":
        cloud = {s for s, path in owners.items() if path.stem == "cloud"}
        steps = teardown_steps("cloud", cloud, versions.get)
        return [*steps, "ebs"]
    return targets(mode, set(versions))


def _review(steps, owners):
    for stack in steps:
        if stack in DEPENDENTS:
            retire_stack.preflight(stack)
        elif stack != "ebs" and stack not in owners:
            print("INCLUDES standalone stack:", stack)
        print("DESTROY", stack)
    print("Order:", " -> ".join(steps))
    if "storage" in steps and "oidc" not in steps:
        require(not retire_stack.check_binding(), "Detach issuer access first")


def _run(steps, versions, owners, disks):
    for stack in steps:
        if stack == "ebs":
            ebs.purge(disks, False)
        elif stack in DEPENDENTS:
            require(
                state_version(stack) == versions[stack], "Concurrent change: " + stack
            )
            if stack == "oidc" and "storage" in versions:
                require(
                    state_version("storage") == versions["storage"],
                    "Storage changed before issuer retirement",
                )
            targets(stack, {s for s in DEPENDENTS[stack] if active(s)})
            retire_stack.retire(stack)
            if stack == "oidc" and "storage" in steps:
                # Removing the single OAC grant legitimately changes storage state.
                versions["storage"] = state_version("storage")
        else:
            _workload(stack, versions[stack], owners.get(stack))


def _record_cloud(preview):
    nodes = managed("cloud", "aws_instance")
    require(nodes, "No managed Cloud nodes")
    if preview:
        for vid, entry in ebs.discover("cloud", nodes).items():
            print("RECORD EBS", vid, entry["kind"])
    else:
        ebs.remember("cloud", nodes)


def execute(mode, preview):
    account = os.environ["TF_VAR_account_id"]
    ensure_account(account)
    require(
        aws(os.environ["AWS_PROFILE"], "sts", "get-caller-identity")["Account"]
        == account,
        "AWS account mismatch",
    )
    if preview:
        print("PREVIEW ONLY. No changes to AWS, Terraform or local records.")
    if mode == "record-ebs":
        return _record_cloud(preview)
    if mode == "ebs":
        ebs.purge(set(ebs.records()), preview)
        return
    versions = {stack: state_version(stack) for stack in STACKS if active(stack)}
    owners = _owners(versions) if mode in ("all", "cloud-all") else {}
    steps = _selection(mode, versions, owners)
    disks = ebs.candidates(steps, mode == "all") if "ebs" in steps else set()
    if "ebs" in steps and not disks:
        steps.remove("ebs")
    if not steps:
        print("Nothing managed in scope.")
        return
    _review(steps, owners)
    if preview:
        return
    phrase = "destroy-" + mode
    require(input(f"Type {phrase} to review each step: ") == phrase, "Cancelled")
    _run(steps, versions, owners, disks)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument(
        "mode", choices=[*ALIASES, *DEPENDENTS, "cloud-all", "ebs", "record-ebs", "all"]
    )
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    try:
        require(
            os.path.samefile("/proc/self/fd/9", "infra.sh"), "Run via bash infra.sh"
        )
        cfg = settings(Path(".env"), os.environ)
        os.environ.update(cfg)
        os.environ["TF_VAR_region"] = REGION
        execute(ALIASES.get(args.mode, args.mode), args.preview)
    except (
        QueryError,
        subprocess.CalledProcessError,
        ValueError,
        KeyError,
        OSError,
        TypeError,
        EOFError,
    ) as exc:
        raise SystemExit(
            "Stopped. Review local state and EBS records before retry: "
            + type(exc).__name__
        ) from None


if __name__ == "__main__":
    main()
