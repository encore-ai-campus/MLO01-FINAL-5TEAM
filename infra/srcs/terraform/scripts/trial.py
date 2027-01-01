"""Coordinate existing stack commands. Never pass an approval flag or store state bodies."""

import argparse
import ipaddress
import json
import os
import re
import subprocess
from pathlib import Path

from scripts.doctor import REGION, QueryError, aws, frontend_image, settings
from scripts.identity_bridge import validate_binding
from scripts.local_state import (
    ROOT,
    ensure_account,
    read_trial,
    save_trial,
    state_version,
)
from scripts.pgbackrest import repository
from scripts.power import check_config, check_reuse
from scripts.sizes import cloud_types, select_size


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def run_stack(action, mode, *extra, capture=False):
    result = subprocess.run(
        ["bash", "infra.sh", action, "--mode", mode, *extra],
        pass_fds=(9,),
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout


def teardown_steps(mode, owned, deployed):
    """Include only this trial's resources that other workloads no longer need."""
    steps = [mode] if mode in owned else []
    if "bastion" in owned:
        other = "hybrid" if mode == "cloud" else "cloud"
        if deployed(other):
            print("KEEP shared bastion (EC2/EBS/public IPv4):", other)
        else:
            steps.append("bastion")
    if "network" in owned:
        users = [
            s for s in ("cloud", "hybrid", "bastion") if s not in steps and deployed(s)
        ]
        if users:
            print("KEEP shared network (NAT/EIP charges):", *users)
        else:
            steps.append("network")
    return steps


class Trial:
    def __init__(self, mode, cfg):
        self.mode = mode
        self.cfg = cfg
        self.profile = cfg.get("AWS_PROFILE")
        self.account = cfg.get("TF_VAR_account_id", "")
        self.data = cfg.get("TF_VAR_data_bucket")
        require(
            self.profile and re.fullmatch(r"\d{12}", self.account),
            "Check profile/account",
        )
        self.path = ROOT / "trials" / (mode + ".json")
        self.snapshots = {}
        self.stacks = ["network", "bastion", mode]
        if mode == "cloud":
            self.stacks += ["storage", "oidc", "identity"]

    def save(self):
        save_trial(self.path, self.owned)

    def bucket_exists(self, name):
        args = ("--bucket", name, "--expected-bucket-owner", self.account)
        try:
            aws(self.profile, "s3api", "head-bucket", *args)
        except QueryError as exc:
            if str(exc) in ("404", "NotFound", "NoSuchBucket"):
                return False
            raise
        require(
            aws(self.profile, "s3api", "get-bucket-location", *args).get(
                "LocationConstraint"
            )
            == REGION,
            "Wrong bucket region",
        )
        return True

    def version(self, stack):
        return state_version(stack)

    def inspect(self, stack):
        before = self.version(stack)
        if not before:
            return None, {}
        # An unchanged state digest needs no additional backend init or provider checksum pass.
        key = (stack, before)
        if key not in self.snapshots:
            outputs = json.loads(run_stack("inspect", stack, capture=True))
            require(before == self.version(stack), stack + " changed during inspection")
            self.snapshots[key] = (
                (None, {})
                if outputs is None
                else (before, {k: v["value"] for k, v in outputs.items()})
            )
        return self.snapshots[key]

    def load(self):
        self.owned = read_trial(self.path)
        self.current = {}
        self.outputs = {}
        for stack in self.stacks:
            version, outputs = self.inspect(stack)
            if version:
                self.current[stack] = version
            self.outputs[stack] = outputs
        for stack, version in self.owned.items():
            require(
                stack in ("network", "bastion", self.mode)
                and version
                and self.current.get(stack) == version,
                stack
                + " state changed outside trial. Inspect manually. No automatic takeover.",
            )
        if self.mode == "cloud":
            require(
                self.data
                and re.fullmatch("[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", self.data),
                "Set TF_VAR_data_bucket",
            )
            if "storage" in self.current:
                require(
                    self.outputs["storage"].get("data_bucket") == self.data,
                    "Storage bucket mismatch",
                )
            if "cloud" in self.current:
                require(
                    self.outputs["cloud"].get("storage", {}).get("bucket") == self.data,
                    "Cloud bucket mismatch",
                )

    def change(self, action, stack, *extra):
        # Recheck the selected state immediately before handing control to Terraform.
        require(
            self.inspect(stack)[0] == self.current.get(stack),
            "Concurrent change: " + stack,
        )
        run_stack(action, stack, *extra)
        version, outputs = self.inspect(stack)
        if action == "destroy":
            require(not version, stack + " still has resources")
            self.current.pop(stack)
            self.owned.pop(stack)
        else:
            require(version, stack + " apply did not produce a state")
            self.current[stack] = version
            if stack in ("network", "bastion", self.mode):
                self.owned[stack] = version
        self.outputs[stack] = outputs
        if stack in ("network", "bastion", self.mode):
            self.save()

    def matches(self, binding):
        oidc = self.outputs["oidc"].get("oidc") or {}
        return bool(binding) and all(
            binding.get(k) and binding[k] == oidc.get(k)
            for k in ("bucket", "distribution_arn")
        )

    def check_identity(self):
        accounts, _ = validate_binding(self.account, self.data, self.cfg, self.outputs)
        print("Bound Cloud services:", ", ".join(sorted(accounts)))

    def _check_backup(self):
        expected = repository(REGION)
        backup = self.outputs["storage"].get("pgbackrest")
        require(self.data != expected["bucket"], "Separate data and pgBackRest buckets")
        require(backup is None or backup == expected, "pgBackRest storage mismatch")
        require(
            self.bucket_exists(expected["bucket"]) == (backup is not None),
            "pgBackRest storage state and bucket must agree. No external bucket takeover.",
        )
        print(
            "REUSE" if backup else "CREATE persistent",
            "pgBackRest S3",
            expected["bucket"],
        )
        return backup is not None

    def _check_foundation(self, identity):
        require(
            self.data and re.fullmatch("[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", self.data),
            "Set TF_VAR_data_bucket",
        )
        require(
            self.bucket_exists(self.data) == ("storage" in self.current),
            "Storage state and bucket must agree. No external bucket takeover.",
        )
        binding = self.outputs["storage"].get("oidc_binding")
        oidc = self.outputs["oidc"].get("oidc")
        require(
            "oidc" not in self.current or (oidc and oidc.get("bucket") == self.data),
            "Issuer bucket mismatch",
        )
        require(not binding or self.matches(binding), "Foreign or legacy OAC binding")
        require(
            "identity" not in self.current or binding,
            "Persistent IAM exists without a bound issuer. Review state.",
        )
        if "identity" in self.current:
            self.check_identity()
        if identity:
            require(
                binding,
                "Run setup, publish and verify issuer documents before --identity",
            )
            if "identity" not in self.current:
                require(
                    self.cfg.get("TF_VAR_identity_services")
                    and self.cfg.get("TF_VAR_identity_scope"),
                    "Supply approved identity services and scope",
                )
        return binding

    def _prepare_storage(self, preview):
        if self._check_backup():
            print("REUSE storage")
            return
        print("UPDATE" if "storage" in self.current else "CREATE", "persistent storage")
        if not preview:
            self.change("apply", "storage")
            require(
                self.outputs["storage"].get("pgbackrest") == repository(REGION),
                "Missing or mismatched pgBackRest storage output",
            )

    def foundation(self, preview, identity=False):
        binding = self._check_foundation(identity)
        self._prepare_storage(preview)
        print("REUSE" if "oidc" in self.current else "CREATE persistent", "oidc")
        if not preview and "oidc" not in self.current:
            self.change("apply", "oidc")
        if not binding:
            print("ATTACH persistent OAC")
            if not preview:
                self.change("apply", "storage", "--oidc", "attach")
                require(
                    self.matches(self.outputs["storage"].get("oidc_binding")),
                    "OAC not attached",
                )
        if "identity" in self.current:
            print(
                "REUSE persistent Provider and IAM roles. Refresh cluster JWKS with #432."
            )
        elif identity:
            print(
                "VERIFY public documents and CREATE persistent Provider and IAM roles"
            )
            if not preview:
                self.change("apply", "identity")
                self.check_identity()
        else:
            print("Next: #432 publishes discovery/JWKS, then setup --identity")

    def _check_reused_sizes(self):
        if self.mode != "cloud" or "cloud" not in self.current:
            return
        require(
            self.outputs["cloud"].get("pgbackrest") == repository(REGION),
            "Existing Cloud lacks the expected pgBackRest profile. Review before reusing it.",
        )
        expected = cloud_types(self.cfg)
        instances = self.outputs["cloud"].get("instances")
        require(instances, "Cannot verify EC2 sizes: missing Cloud instance outputs")
        for name, node in instances.items():
            requested = expected[node["role"]]
            require(
                node["instance_type"] == requested,
                f"Cloud EC2 size mismatch: {name} is {node['instance_type']}, "
                f"requested {requested}. up does not resize existing nodes. "
                "Use the original sizes or review backups and down --mode cloud --preview first.",
            )

    def _missing_stacks(self, skip_jump):
        targets = ["network"]
        if self.mode == "hybrid" and not self.cfg.get("TF_VAR_onprem"):
            print("Hybrid: no on-prem route requested")
        if self.mode == "cloud":
            print("Cloud: pgBackRest EC2 profile for PostgreSQL 01-03 only")
        if not skip_jump:
            targets.append("bastion")
        targets.append(self.mode)
        require(
            self.mode not in self.current or self.mode in self.owned,
            "Independent workload exists",
        )
        self._check_reused_sizes()
        missing = [s for s in targets if s not in self.current]
        for s in targets:
            print("CREATE" if s in missing else "REUSE", s)
        if not skip_jump:
            print("Generate Ansible inventory")
        return missing

    def _check_inputs(self, missing):
        if self.mode in missing or "bastion" in missing:
            require(
                self.cfg.get("TF_VAR_ami_id") and self.cfg.get("TF_VAR_key_name"),
                "Set AMI and key pair",
            )
        if "network" in missing:
            require(self.cfg.get("TF_VAR_vpc_cidr"), "Set VPC CIDR")
        if "bastion" in missing:
            cidr = self.cfg.get("TF_VAR_admin_cidr", "")
            require(
                cidr.endswith("/32"),
                "Set public TF_VAR_admin_cidr /32 or use --no-bastion",
            )
            ip = ipaddress.IPv4Network(cidr).network_address
            require(ip.is_global and not ip.is_multicast, "Invalid admin address")

    def check_power(self, skip_jump):
        existing = {key: self.outputs[key] for key in self.current}
        try:
            power = check_config(self.cfg.get("TF_VAR_hybrid_power"), self.account)
            check_reuse(self.mode, power, existing, skip_jump)
        except ValueError as error:
            raise SystemExit(f"Hybrid power settings: {error}") from None
        if power.get("dedicated_bastion") and self.inspect("cloud")[0]:
            raise SystemExit("Cloud is active. Keep the bastion shared.")
        allocation = self.cfg.get("TF_VAR_bastion_eip_allocation_id")
        if "network" not in self.current:
            print("Network uses 2 billed EIPs (NAT and bastion), even with --no-bastion.")
        elif allocation:
            network = existing["network"].get("network", {})
            require(
                network.get("bastion_eip", {}).get("allocation_id") == allocation,
                "Existing network uses a different bastion EIP. up does not change it.",
            )
        if self.mode == "hybrid" and power:
            print("Hybrid EC2 power guard (minutes):", power["max_minutes"])
            print(
                "Airflow controls dedicated bastion:",
                power.get("dedicated_bastion", False),
            )

    def up(self, preview, skip_jump, identity=False):
        if self.mode == "cloud" and not preview:
            frontend_image(self.cfg)
        self.check_power(skip_jump)
        missing = self._missing_stacks(skip_jump)
        if preview:
            if self.mode == "cloud":
                self.foundation(True, identity)
            if "bastion" in missing and not self.cfg.get("TF_VAR_admin_cidr"):
                print("BLOCKED: set public TF_VAR_admin_cidr /32 or use --no-bastion")
            return
        self._check_inputs(missing)
        if self.mode == "cloud":
            self.foundation(False, identity)
        for stack in missing:
            self.change("apply", stack)
        if not skip_jump:
            run_stack("inventory", self.mode)
        if self.mode == "cloud":
            run_stack("render", "cloud")
            print("Review manifests and verify current cluster JWKS and STS with #432.")

    def _teardown_targets(self):
        if self.mode == "cloud":
            print(
                "KEEP persistent pgBackRest S3 bucket and backups; remove the profile with Cloud."
            )
            print(
                "KEEP persistent OIDC CloudFront, OAC, IAM Provider, policies and roles. Retire old JWKS via #432."
            )
        return teardown_steps(
            self.mode, self.owned, lambda stack: self.inspect(stack)[0]
        )

    def down(self, preview):
        steps = self._teardown_targets()
        for s in steps:
            print("DESTROY", s)
        print(
            "KEEP local state and unowned stacks. Remaining stacks may incur charges:",
            sorted(set(self.current) - set(steps)),
        )
        print("KEEP EC2 root disks. Retained EBS incurs charges.")
        if self.mode == "cloud":
            print(
                "KEEP CSI EBS. Run bash infra.sh record-ebs before stopping monitoring pods. Do not delete PVCs."
            )
            print(
                "Review PVCs and #432 JWKS retirement. S3 versions and CloudFront may incur charges."
            )
        print("Review costs for retained NAT/EIP and EC2/EBS.")
        if not steps:
            print(
                "No owned stacks eligible for deletion. Independent resources are preserved."
            )
        if preview or not steps:
            return
        require(
            input("Type down-" + self.mode + " to proceed to Terraform reviews: ")
            == "down-" + self.mode,
            "Cancelled",
        )
        for s in steps:
            self.change("destroy", s)

    def execute(self, args):
        require(
            aws(self.profile, "sts", "get-caller-identity")["Account"] == self.account,
            "AWS account mismatch",
        )
        ensure_account(self.account, create=not args.preview)
        if args.preview:
            print("PREVIEW ONLY: no Terraform apply or destroy")
        print("LOCAL state: states/<stack>/terraform.tfstate")
        self.load()
        if args.action == "setup":
            if self.mode == "cloud":
                rerender = args.identity and not args.preview and "cloud" in self.owned
                if rerender:
                    frontend_image(self.cfg)
                self.foundation(args.preview, args.identity)
                if rerender:
                    run_stack("render", "cloud")
            else:
                print("Hybrid uses local state. No separate setup required.")
            return
        if args.action == "up":
            self.up(args.preview, args.no_bastion, args.identity)
        else:
            self.down(args.preview)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["setup", "up", "down"])
    parser.add_argument("--mode", choices=["cloud", "hybrid"], default="cloud")
    parser.add_argument(
        "--size", choices=["small"], help="Cloud deployment test sizing"
    )
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--no-bastion", action="store_true")
    parser.add_argument(
        "--identity",
        action="store_true",
        help="Persistent IAM after #432 public document publication",
    )
    args = parser.parse_args()
    require(
        not args.identity or (args.action in ("setup", "up") and args.mode == "cloud"),
        "--identity requires Cloud setup or up",
    )
    require(not args.no_bastion or args.action == "up", "--no-bastion is for up only")
    cfg = settings(Path(".env"), os.environ)
    select_size(args, cfg)
    for k in list(os.environ):
        if k.startswith("TF_VAR_") and k not in cfg:
            del os.environ[k]
    os.environ.update(cfg)
    try:
        Trial(args.mode, cfg).execute(args)
    except QueryError as exc:
        raise SystemExit(f"AWS query failed: {exc}") from None
    except (
        subprocess.CalledProcessError,
        ValueError,
        KeyError,
        OSError,
        EOFError,
    ) as exc:
        raise SystemExit(
            "Stopped. Check state and trial record before retry: " + type(exc).__name__
        ) from None


if __name__ == "__main__":
    main()
