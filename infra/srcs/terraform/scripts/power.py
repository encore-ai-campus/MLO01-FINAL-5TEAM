"""Validate hybrid power settings before creating infrastructure. Build the Lambda locally."""

import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

from scripts.local_state import active, managed, safe


def check_config(raw, account):
    if not raw:
        return {}
    config = json.loads(raw)
    if not isinstance(config, dict) or config.keys() - {
        "principal_arn",
        "max_minutes",
        "dedicated_bastion",
    }:
        raise ValueError(
            "Expected TF_VAR_hybrid_power JSON with only documented fields"
        )
    arn = config.get("principal_arn")
    pattern = rf"arn:aws:iam::{account}:(role|user)/([A-Za-z0-9+=,.@_-]+/)*[A-Za-z0-9+=,.@_-]+"
    if not isinstance(arn, str) or not re.fullmatch(pattern, arn):
        raise ValueError("Expected one same-account Airflow IAM role or user ARN")
    minutes = config.get("max_minutes")
    if type(minutes) is not int or minutes < 1:
        raise ValueError("max_minutes must be a positive whole number")
    if type(config.get("dedicated_bastion", False)) is not bool:
        raise ValueError("dedicated_bastion must be true or false")
    return config


def check_reuse(mode, config, existing, skip_jump):
    dedicated = config.get("dedicated_bastion", False)
    if dedicated and (mode == "cloud" or skip_jump):
        raise ValueError(
            "Dedicated hybrid bastion conflicts with Cloud or --no-bastion"
        )
    for stack, outputs in existing.items():
        if stack not in ("hybrid", "bastion"):
            continue
        actual = outputs.get("power_control") or {}
        expected = config if stack == "hybrid" or dedicated else {}
        if any(
            actual.get(k) != expected.get(k) for k in ("principal_arn", "max_minutes")
        ):
            raise ValueError(
                f"{stack} power settings differ. up cannot update existing stacks."
            )


def build_zip():
    cache = safe(Path(".cache"))
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        package = Path(tmp) / "watchdog.zip"
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr(
                zipfile.ZipInfo("watchdog.py"),
                Path("modules/power/watchdog.py").read_bytes(),
            )
        package.replace(cache / "watchdog.zip")


def prepare(stack, config):
    dedicated = config.get("dedicated_bastion", False)
    if stack == "cloud" and (dedicated or managed("bastion", "aws_lambda_function")):
        raise ValueError("Cannot share a power-managed hybrid bastion with Cloud")
    if stack == "bastion" and dedicated and active("cloud"):
        raise ValueError("Cloud is active. Keep the bastion shared.")
    if config and (stack == "hybrid" or (stack == "bastion" and dedicated)):
        build_zip()


if __name__ == "__main__":
    try:
        prepare(
            sys.argv[1], check_config(os.getenv("TF_VAR_hybrid_power"), sys.argv[2])
        )
    except ValueError as error:
        sys.exit(str(error))
