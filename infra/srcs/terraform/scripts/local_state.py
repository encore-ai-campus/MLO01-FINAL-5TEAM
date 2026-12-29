"""Guard local Terraform state. Always invoked at the Terraform project root."""

import argparse
import json
import re
from pathlib import Path

ROOT = Path("states")
STACKS = ("network", "bastion", "cloud", "hybrid", "storage", "oidc", "identity")


def safe(path):
    if path.is_symlink():
        raise SystemExit(f"Refusing a symlink in local state: {path}")
    return path


def _check_paths(stack):
    if stack not in STACKS:
        raise SystemExit("Invalid local stack")
    directory = safe(safe(ROOT) / stack)
    path = safe(directory / "terraform.tfstate")
    if safe(directory / ".terraform.tfstate.lock.info").exists():
        raise SystemExit(f"{stack} is locked. Check running Terraform commands.")
    if path.exists():
        if not path.is_file():
            raise SystemExit(f"Invalid state path: {path}")
    elif any(directory.glob("terraform.tfstate.*")):
        raise SystemExit(
            f"{stack} state missing. Review local backups before continuing."
        )
    return path


def _read(stack):
    path = _check_paths(stack)
    if not path.exists():
        return path, []
    try:
        data = json.loads(path.read_bytes())
        if data["version"] != 4 or not isinstance(data["resources"], list):
            raise ValueError
        for item in data["resources"]:
            if item["mode"] not in ("managed", "data") or not isinstance(
                item["instances"], list
            ):
                raise ValueError
        return path, data["resources"]
    except (KeyError, OSError, ValueError, TypeError) as exc:
        raise SystemExit(
            f"Invalid local state for {stack}. Check or restore it before continuing."
        ) from exc


def state_file(stack):
    return _read(stack)[0]


def active(stack):
    return any(
        item["mode"] == "managed" and item["instances"] for item in _read(stack)[1]
    )


def ensure_account(account, create=False):
    if not re.fullmatch(r"[0-9]{12}", account):
        raise SystemExit("Invalid account ID")
    marker = safe(safe(ROOT) / "account_id")
    safe(ROOT / "trials")
    if marker.exists():
        if marker.read_text(encoding="ascii").strip() != account:
            raise SystemExit("Local Terraform state belongs to a different AWS account")
        return
    if any(ROOT.rglob("*.tfstate*")) or any((ROOT / "trials").glob("*.json")):
        raise SystemExit(
            "Missing local account marker. Restore the matching states/ directory."
        )
    if any(Path("generated/trials").rglob("*.json")) or any(
        Path("environments").glob("*/terraform.tfstate*")
    ):
        raise SystemExit(
            "Legacy trial or state detected. Review migration before using local state."
        )
    if create:
        ROOT.mkdir(mode=0o700, exist_ok=True)
        with marker.open("x", encoding="ascii") as stream:
            stream.write(account + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("account")
    parser.add_argument("stack", choices=STACKS)
    parser.add_argument("--create", action="store_true")
    parser.add_argument("--guard", nargs="+", choices=STACKS, default=[])
    args = parser.parse_args()
    ensure_account(args.account, create=args.create)
    path = state_file(args.stack)
    for child in args.guard:
        if active(child):
            raise SystemExit(f"{args.stack} is in use by {child}")
    if args.create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)


if __name__ == "__main__":
    main()
