"""Guard local Terraform state. Always invoked at the Terraform project root."""

import argparse
import hashlib
import json
import re
import tempfile
import time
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


def state_version(stack):
    path = state_file(stack)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def active(stack):
    return any(
        item["mode"] == "managed" and item["instances"] for item in _read(stack)[1]
    )


def managed(stack, resource_type):
    return [
        instance["attributes"]
        for item in _read(stack)[1]
        if item["mode"] == "managed" and item.get("type") == resource_type
        for instance in item["instances"]
    ]


def remember_disks(stack):
    nodes = managed(stack, "aws_instance")
    if nodes:
        from scripts.ebs import remember

        remember(stack, nodes)


def read_trial(path):
    safe(path.parent)
    safe(path)
    if not path.exists():
        return {}
    try:
        owned = json.loads(path.read_text(encoding="utf8"))
    except (ValueError, OSError) as exc:
        raise SystemExit(f"Cannot read trial record {path}. Inspect manually.") from exc
    if not isinstance(owned, dict):
        raise SystemExit(f"Invalid trial record {path}")
    return owned


def save_trial(path, owned):
    safe(path.parent).mkdir(parents=True, exist_ok=True)
    safe(path)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf8", dir=path.parent, delete=False
    ) as record:
        record.write(json.dumps(owned, indent=2) + "\n")
    # Windows/DrvFS can briefly hold an open handle after each write.
    for delay in (0.05, 0.1, 0.2, None):
        try:
            Path(record.name).replace(path)
            break
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def _bastion_owner():
    owner = None
    for mode in ("cloud", "hybrid"):
        path = ROOT / "trials" / f"{mode}.json"
        owned = read_trial(path)
        if "bastion" in owned:
            if owner:
                raise SystemExit("Conflicting bastion ownership. Inspect both trials.")
            owner = path, owned
    return owner


def check_bastion_destroy():
    """Snapshot the owning trial under the launcher's lock, before Terraform runs."""
    owner = _bastion_owner()
    if not owner:
        return ""
    path, owned = owner
    if not active("bastion") or state_version("bastion") != owned["bastion"]:
        raise SystemExit("Bastion state changed outside trial. Inspect manually.")
    return f"{path.stem}:{owned['bastion']}"


def release_bastion(expected):
    """A successful standalone destroy releases only the original bastion."""
    owner = _bastion_owner()
    if not owner:
        raise SystemExit("Missing trial record after bastion destroy.")
    path, owned = owner
    if expected != f"{path.stem}:{owned['bastion']}":
        raise SystemExit("Bastion ownership changed during destroy. Inspect manually.")
    if not state_file("bastion").exists() or active("bastion"):
        raise SystemExit("Cannot confirm empty bastion state. Trial record unchanged.")
    del owned["bastion"]
    save_trial(path, owned)
    print(f"Released bastion from {path.stem}. A standalone replacement will be kept.")


def ensure_account(account, create=False):
    if not re.fullmatch(r"[0-9]{12}", account):
        raise SystemExit("Invalid account ID")
    marker = safe(safe(ROOT) / "account_id")
    safe(ROOT / "trials")
    if marker.exists():
        if marker.read_text(encoding="ascii").strip() != account:
            raise SystemExit("Local Terraform state belongs to a different AWS account")
        return
    if (
        any(ROOT.rglob("*.tfstate*"))
        or any((ROOT / "trials").glob("*.json"))
        or safe(ROOT / "retained-ebs.json").exists()
    ):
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
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--retain-ebs", action="store_true")
    operation.add_argument("--check-bastion-destroy", action="store_true")
    operation.add_argument("--release-bastion")
    args = parser.parse_args()
    ensure_account(args.account, create=args.create)
    if args.retain_ebs:
        remember_disks(args.stack)
        return
    if args.check_bastion_destroy or args.release_bastion is not None:
        if args.stack != "bastion" or args.create or args.guard:
            parser.error("Bastion ownership checks require the bastion stack alone")
        if args.check_bastion_destroy:
            print(check_bastion_destroy())
        else:
            release_bastion(args.release_bastion)
        return
    path = state_file(args.stack)
    for child in args.guard:
        if active(child):
            raise SystemExit(f"{args.stack} is in use by {child}")
    if args.create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)


if __name__ == "__main__":
    main()
