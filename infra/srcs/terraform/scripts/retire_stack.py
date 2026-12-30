"""Reviewed, short-lived Terraform roots for retiring persistent #430 stacks."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from scripts.doctor import REGION, aws
from scripts.local_state import active, managed, safe, state_file, state_version
from scripts.pgbackrest import repository
from scripts.trial import require

ALLOWED = {
    "identity": {
        "aws_iam_openid_connect_provider.cluster",
        "aws_iam_role.service",
        "aws_iam_role_policy_attachment.service",
        "aws_iam_policy.data",
    },
    "oidc": {
        "aws_cloudfront_origin_access_control.oidc",
        "aws_cloudfront_cache_policy.oidc",
        "aws_cloudfront_function.reject",
        "aws_cloudfront_distribution.issuer",
    },
    "storage": {
        f"aws_s3_bucket{suffix}.{name}"
        for name in ("this", "pgbackrest")
        for suffix in (
            "",
            "_ownership_controls",
            "_public_access_block",
            "_server_side_encryption_configuration",
            "_policy",
        )
    }
    | {"aws_s3_bucket_versioning.this"},
}
PLAN = "review.tfplan"


def output(stack, key):
    path = state_file(stack)
    if not path.exists():
        return None
    return json.loads(path.read_bytes()).get("outputs", {}).get(key, {}).get("value")


def buckets():
    names = {os.environ["TF_VAR_data_bucket"], repository(REGION)["bucket"]}
    items = managed("storage", "aws_s3_bucket")
    require(len(names) == 2 and items, "Check both S3 names and storage state")
    for bucket in items:
        require(
            bucket["id"] == bucket["bucket"] and bucket["id"] in names,
            "Unexpected S3 bucket in storage",
        )
        tags = bucket["tags_all"]
        require(
            tags["Project"] == "mlo430" and tags["Mode"] == "storage",
            "Foreign S3 bucket",
        )
        location = aws(
            os.environ["AWS_PROFILE"],
            "s3api",
            "get-bucket-location",
            "--bucket",
            bucket["id"],
            "--expected-bucket-owner",
            os.environ["TF_VAR_account_id"],
        )
        require(
            location.get("LocationConstraint") == REGION, "Wrong S3 owner or region"
        )
    return sorted(item["id"] for item in items)


def check_binding():
    binding = output("storage", "oidc_binding")
    if not binding:
        return False
    issuer = output("oidc", "oidc")
    require(
        issuer
        and binding["bucket"] == issuer["bucket"] == os.environ["TF_VAR_data_bucket"]
        and binding["distribution_arn"] == issuer["distribution_arn"],
        "Foreign or stale S3 origin binding. Review before teardown.",
    )
    return True


def preflight(stack):
    if stack == "storage":
        names = buckets()
        print("PERMANENT S3 LOSS including versions, WAL and backups:", *names)
        return names
    context = output(stack, "oidc" if stack == "oidc" else "binding")
    require(
        context
        and context["account_id"] == os.environ["TF_VAR_account_id"]
        and context["region"] == REGION
        and context["bucket"] == os.environ["TF_VAR_data_bucket"],
        "Persistent stack/account/bucket mismatch: " + stack,
    )
    if stack == "oidc" and check_binding():
        buckets()
        print("DETACH issuer access from the application bucket first")


def stage(directory, stack, step):
    # Same depth as environments/<stack>. Keep the exact local backend and pinned
    # provider. A retirement root contains no resource declarations on destroy.
    source = Path("environments") / stack
    files = ["settings.tf", ".terraform.lock.hcl"]
    if step != "destroy":
        require(
            stack == "storage" and step in ("detach", "enable-purge"), "Invalid S3 step"
        )
        files.extend(["main.tf", "pgbackrest.tf", "pgbackrest.json"])
    for name in files:
        shutil.copyfile(source / name, directory / name)
    settings = (directory / "settings.tf").read_text(encoding="utf8")
    require(
        f'path = "../../states/{stack}/terraform.tfstate"' in settings,
        "Unexpected backend path",
    )
    if step == "enable-purge":
        # The AWS provider requires a successful apply before destroying nonempty buckets.
        (directory / "purge_override.tf").write_text(
            'resource "aws_s3_bucket" "this" { force_destroy = true }'
            "\n"
            'resource "aws_s3_bucket" "pgbackrest" { force_destroy = true }'
            "\n",
            encoding="utf8",
        )


def _terraform(directory, *args, capture=False):
    if Path(".cache/linux-amd64/terraform").is_file():
        command = ["bash", "scripts/linux-tf.sh", directory.name]
    else:
        command = ["terraform", "-chdir=" + str(directory)]
    env = {
        **os.environ,
        "TF_VAR_bucket_name": os.environ["TF_VAR_data_bucket"],
        "TF_VAR_oidc_binding": "null",
        "TF_VAR_region": REGION,
    }
    result = subprocess.run(
        [*command, *args],
        check=True,
        text=True,
        env=env,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout


def _only_remove_grant(before, after):
    previous = json.loads(before)
    policy = json.loads(after)
    previous["Statement"] = [
        s for s in previous["Statement"] if s.get("Sid") != "ReadOIDCPublicDocuments"
    ]
    return (
        policy == previous
        and len(policy["Statement"]) == 1
        and policy["Statement"][0]["Sid"] == "DenyInsecureTransport"
        and policy["Statement"][0]["Effect"] == "Deny"
    )


def _storage_change(address, change, step):
    before, after = change["before"], change["after"]
    if step == "detach":
        require(
            address == "aws_s3_bucket_policy.this"
            and after == {**before, "policy": after["policy"]}
            and _only_remove_grant(before["policy"], after["policy"]),
            "Unexpected OAC change",
        )
    else:
        require(
            address in ("aws_s3_bucket.this", "aws_s3_bucket.pgbackrest")
            and after == {**before, "force_destroy": True},
            "Unexpected S3 update",
        )


def check_plan(plan, stack, step):
    require(isinstance(plan.get("resource_changes"), list), "Missing Terraform diff")
    for item in plan.get("resource_changes", []):
        change = item["change"]
        if change["actions"] == ["no-op"]:
            continue
        address = item["type"] + "." + item["name"]
        require(
            not item.get("module_address") and address in ALLOWED[stack],
            "Unrecognized resource in retirement plan: " + address,
        )
        if step == "destroy":
            require(change["actions"] == ["delete"], "Expected a deletion-only plan")
        else:
            require(change["actions"] == ["update"], "Only in-place S3 changes allowed")
            _storage_change(address, change, step)


def reviewed_step(stack, step):
    version = state_version(stack)
    safe(Path(".cache")).mkdir(exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=".cache", prefix=f"retire-{stack}-") as tmp:
        directory = Path(tmp)
        stage(directory, stack, step)
        _terraform(directory, "init", "-input=false", "-lockfile=readonly")
        flags = ["-destroy"] if step == "destroy" else []
        _terraform(
            directory,
            "plan",
            "-input=false",
            "-lock-timeout=60s",
            "-out=" + PLAN,
            *flags,
        )
        plan = json.loads(_terraform(directory, "show", "-json", PLAN, capture=True))
        check_plan(plan, stack, step)
        phrase = f"{step}-{stack}"
        require(
            input(f"Review the saved Terraform plan. Type {phrase}: ") == phrase,
            "Cancelled",
        )
        require(state_version(stack) == version, "State changed during review")
        _terraform(directory, "apply", "-input=false", "-lock-timeout=60s", PLAN)


def retire(stack):
    names = preflight(stack)
    if stack == "oidc" and check_binding():
        reviewed_step("storage", "detach")
        require(not check_binding(), "S3 issuer access still bound")
    if stack == "storage":
        require(not check_binding(), "Detach issuer before deleting storage")
        phrase = "erase " + " ".join(names)
        require(
            input(f"Erase ALL versions and backups. Type {phrase}: ") == phrase,
            "Cancelled",
        )
        if not all(
            b.get("force_destroy") is True for b in managed("storage", "aws_s3_bucket")
        ):
            reviewed_step(stack, "enable-purge")
        require(
            all(
                b.get("force_destroy") is True
                for b in managed("storage", "aws_s3_bucket")
            ),
            "S3 purge was not enabled",
        )
    reviewed_step(stack, "destroy")
    require(
        state_file(stack).exists() and not active(stack),
        "Incomplete teardown: " + stack,
    )
