"""Read-only Seoul preflight. Local state checks only. No Terraform init or credential output."""

import argparse
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

from scripts.pgbackrest import repository
from scripts.power import check_config
from scripts.sizes import cloud_types, select_size

REGION = "ap-northeast-2"
CANONICAL = "099720109477"
NOBLE = "ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-"
MODES = (
    "storage",
    "network",
    "bastion",
    "hybrid",
    "cloud",
    "oidc",
    "identity",
)
COMPUTE = {"cloud", "bastion", "hybrid"}
READS = {
    "sts": {"get-caller-identity"},
    "ec2": {
        "describe-availability-zones",
        "describe-vpcs",
        "describe-images",
        "describe-key-pairs",
        "describe-instance-type-offerings",
        "describe-instances",
        "describe-instance-types",
        "describe-addresses",
        "describe-capacity-reservations",
    },
    "service-quotas": {"get-service-quota"},
    "s3api": {
        "list-buckets",
        "head-bucket",
        "get-bucket-location",
    },
    "iam": {"simulate-principal-policy"},
}
ACTIONS = {
    "storage": "s3:PutBucketOwnershipControls s3:CreateBucket s3:PutBucketVersioning s3:PutBucketPolicy s3:PutBucketPublicAccessBlock s3:PutEncryptionConfiguration",
    "network": "ec2:CreateVpc ec2:CreateSubnet ec2:AllocateAddress ec2:CreateNatGateway ec2:CreateVpcEndpoint ec2:CreateInternetGateway ec2:DeleteNatGateway ec2:ReleaseAddress",
    "cloud": "elasticloadbalancing:CreateLoadBalancer elasticloadbalancing:CreateTargetGroup elasticloadbalancing:CreateListener elasticloadbalancing:RegisterTargets elasticloadbalancing:DeleteLoadBalancer cloudfront:CreateDistribution cloudfront:CreateVpcOrigin cloudfront:CreateCachePolicy cloudfront:CreateOriginRequestPolicy cloudfront:CreateResponseHeadersPolicy cloudfront:UpdateDistribution cloudfront:DeleteDistribution cloudfront:DeleteVpcOrigin",
    "identity": "iam:CreateOpenIDConnectProvider iam:GetOpenIDConnectProvider iam:DeleteOpenIDConnectProvider iam:CreateRole iam:UpdateAssumeRolePolicy iam:CreatePolicy iam:CreatePolicyVersion iam:AttachRolePolicy iam:DetachRolePolicy iam:DeleteRole iam:DeletePolicy",
}
ACTIONS["oidc"] = (
    "cloudfront:CreateDistribution cloudfront:CreateOriginAccessControl cloudfront:CreateFunction cloudfront:PublishFunction cloudfront:CreateCachePolicy cloudfront:UpdateDistribution"
)
ACTIONS["cloud"] += (
    " iam:CreateRole iam:TagRole iam:PutRolePolicy iam:GetRolePolicy iam:DeleteRolePolicy"
    " iam:CreateInstanceProfile iam:TagInstanceProfile iam:GetInstanceProfile"
    " iam:AddRoleToInstanceProfile iam:PassRole iam:RemoveRoleFromInstanceProfile"
    " iam:DeleteInstanceProfile iam:DeleteRole"
)


def frontend_image(cfg):
    image = cfg.get("CLOUD_FRONTEND_IMAGE", "")
    if not re.fullmatch(
        r"seonghyeonjo2/final-project:web-sha-[0-9a-f]{7,40}@sha256:[0-9a-f]{64}",
        image,
    ):
        raise ValueError(
            "Set CLOUD_FRONTEND_IMAGE to the approved GitOps frontend "
            "seonghyeonjo2/final-project:web-sha-<commit>@sha256:<digest>"
        )
    return image


def settings(path, env):
    # Never source .env. Parse only relevant literal assignments.
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            m = re.fullmatch(
                r"(?:export\s+)?(AWS_PROFILE|CLOUD_FRONTEND_IMAGE|CLOUD_DAILY_IMAGE|CLOUD_LIVE_RUN_ID|CLOUD_KAFKA_CLUSTER_ID|TF_VAR_\w+)=(.*)",
                line.strip(),
            )
            if not m:
                continue
            parts = shlex.split(m[2], comments=True)
            if len(parts) > 1:
                raise ValueError("quote values")
            values[m[1]] = parts[0] if parts else ""
    for key, value in env.items():
        if key in (
            "AWS_PROFILE",
            "CLOUD_FRONTEND_IMAGE",
            "CLOUD_DAILY_IMAGE",
            "CLOUD_LIVE_RUN_ID",
            "CLOUD_KAFKA_CLUSTER_ID",
        ) or key.startswith("TF_VAR_"):
            values[key] = value
    return {
        k: v.strip()
        for k, v in values.items()
        if not v.startswith("REPLACE_") and v.strip()
    }


class QueryError(Exception):
    pass


def execute(args, timeout=25):
    try:
        result = subprocess.run(
            args,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={
                **os.environ,
                "ANSIBLE_LOCAL_TEMP": str(Path(".cache/ansible-local").resolve()),
                "KUBECONFIG": os.devnull,
                "AWS_PAGER": "",
                "AWS_CLI_AUTO_PROMPT": "off",
                "AWS_MAX_ATTEMPTS": "2",
                "AWS_EC2_METADATA_DISABLED": "true",
                "CHECKPOINT_DISABLE": "1",
            },
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QueryError(type(exc).__name__) from None
    if result.returncode:
        code = re.search(r"An error occurred \(([\w.:-]+)\)", result.stderr)
        raise QueryError(code[1] if code else "CLI/network/profile error")
    return result.stdout.strip()


def aws(profile, service, operation, *args):
    if operation not in READS[service]:
        raise ValueError("Not a preflight operation")
    out = execute(
        [
            "aws",
            "--profile",
            profile,
            "--region",
            REGION,
            "--output",
            "json",
            "--no-cli-pager",
            "--cli-connect-timeout",
            "5",
            "--cli-read-timeout",
            "12",
            service,
            operation,
            *args,
        ]
    )
    return json.loads(out or "{}")


def standard(kind):
    family = kind.split(".")[0]
    return bool(re.match(r"^(?:[acdhimrtz][0-9]|hpc|im4|is4|i[0-9])", family))


def used_vcpus(reservations):
    return sum(
        i["CpuOptions"]["CoreCount"] * i["CpuOptions"]["ThreadsPerCore"]
        for r in reservations
        for i in r["Instances"]
        if standard(i["InstanceType"])
        and not i.get("InstanceLifecycle")
        and i.get("Placement", {}).get("Tenancy") != "host"
    )


class Doctor:
    def __init__(self, mode, config, suggest=False, no_bastion=False):
        self.no_bastion = no_bastion
        self.mode, self.cfg, self.suggest = mode, config, suggest
        self.profile = config.get("AWS_PROFILE", "")
        self.account = config.get("TF_VAR_account_id", "")
        self.counts = Counter()

    def report(self, status, message):
        self.counts[status] += 1
        print(f"[{status}] {message}", flush=True)

    def check(self, ok, message):
        self.report("OK" if ok else "FAIL", message)

    def query(self, *args):
        return aws(self.profile, *args)

    def attempt(self, label, func):
        try:
            return func()
        except QueryError as exc:
            self.report(
                "DENIED"
                if str(exc)
                in {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation"}
                else "UNKNOWN",
                f"{label}: {exc}",
            )
        except (ValueError, TypeError, KeyError, IndexError):
            self.report("UNKNOWN", f"{label}: invalid response or input")
        return None

    def tools(self):
        self.check(sys.version_info >= (3, 10), f"Python {sys.version.split()[0]}")
        required = {"aws": ["--version"], "terraform": ["version", "-json"]}
        if self.mode in COMPUTE and not self.no_bastion:
            required["ansible-playbook"] = ["--version"]
        if self.mode in ("cloud", "identity"):
            required["kubectl"] = ["version", "--client", "-o", "json"]
            try:
                import yaml

                self.check(yaml.__version__ == "6.0.3", f"PyYAML {yaml.__version__}")
            except ImportError:
                self.report("FAIL", "PyYAML missing")
        for name, flags in required.items():
            if not shutil.which(name):
                self.report("FAIL", name + " missing")
                continue
            self.tool_version(name, flags)

    def tool_version(self, name, flags):
        try:
            raw = execute([name, *flags])
            if name == "terraform":
                version = json.loads(raw)["terraform_version"]
                self.check(
                    (1, 11) <= tuple(map(int, version.split(".")[:2])) < (2, 0),
                    f"Terraform {version}",
                )
            elif name == "kubectl":
                self.report(
                    "OK",
                    "kubectl " + json.loads(raw)["clientVersion"]["gitVersion"],
                )
            else:
                self.check(
                    name != "aws" or raw.startswith("aws-cli/2."),
                    raw.splitlines()[0].split(" Python/")[0],
                )
        except (QueryError, ValueError, KeyError, IndexError):
            self.report("FAIL", name + " version unavailable")

    def bucket(self):
        self.check_bucket(
            "TF_VAR_data_bucket",
            self.cfg.get("TF_VAR_data_bucket", ""),
            self.mode == "storage",
        )

    def backup_bucket(self):
        from scripts.local_state import state_file

        expected = repository(REGION)
        name = expected["bucket"]
        if name == self.cfg.get("TF_VAR_data_bucket"):
            self.report("FAIL", "pgBackRest requires a separate bucket")
            return
        try:
            state = state_file("storage")
        except SystemExit:
            self.report("FAIL", "Check storage state and locks before pgBackRest setup")
            return
        outputs = (
            json.loads(state.read_bytes()).get("outputs", {}) if state.exists() else {}
        )
        managed = outputs.get("pgbackrest", {}).get("value")
        if managed is not None and managed != expected:
            self.report("FAIL", "pgBackRest storage name or region mismatch")
            return
        self.check_bucket("pgBackRest S3", name, managed is None, collision="FAIL")

    def check_bucket(self, key, name, create, *, collision="WARN"):
        if not re.fullmatch("[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", name):
            self.report("FAIL", key + " missing or invalid")
            return
        args = ("--bucket", name, "--expected-bucket-owner", self.account)
        try:
            self.query("s3api", "head-bucket", *args)
        except QueryError as exc:
            if str(exc) in ("404", "NoSuchBucket", "NotFound"):
                self.report(
                    "WARN" if create else "FAIL",
                    f"{key}: not found (404), availability unconfirmed; check storage",
                )
                return
            if str(exc) == "403":
                self.report("UNKNOWN", key + ": 403, ownership or access not confirmed")
                owned = self.query("s3api", "list-buckets", "--prefix", name)["Buckets"]
                listed = any(b["Name"] == name for b in owned)
                self.check(
                    listed,
                    key
                    + (" listed" if listed else " absent")
                    + " in account bucket list",
                )
                return
            raise
        region = (
            self.query("s3api", "get-bucket-location", *args).get("LocationConstraint")
            or "us-east-1"
        )
        self.check(region == REGION, f"{key}: owner matches, region={region}")
        if create:
            self.report(
                collision,
                key + " already exists; verify state ownership before reuse",
            )

    def local_state(self):
        from scripts.local_state import active, ensure_account

        try:
            ensure_account(self.account)
            existing = active(self.mode)
            status = "managed resources" if existing else "fresh or empty"
            self.report(
                "OK", f"Local state states/{self.mode}/terraform.tfstate ({status})"
            )
            deps = {
                "cloud": ("network",),
                "bastion": ("network",),
                "hybrid": ("network",),
                "oidc": ("storage",),
                "identity": ("storage", "oidc"),
            }
            for dep in deps.get(self.mode, ()):
                if active(dep):
                    self.report("OK", f"Local {dep} state present")
                elif self.mode in ("hybrid", "cloud") and not existing:
                    self.report(
                        "INFO", f"New {dep} will be prepared by up --mode {self.mode}"
                    )
                else:
                    self.report("FAIL", f"Missing local {dep} state")
                    return False
        except (SystemExit, OSError, ValueError):
            self.report(
                "FAIL",
                "Local state unavailable. Check account binding, paths, permissions and locks.",
            )
            return False
        return True

    def network(self):
        cidr = self.cfg.get("TF_VAR_vpc_cidr", "")
        try:
            net = ipaddress.IPv4Network(cidr)
        except ValueError:
            self.report("FAIL", "TF_VAR_vpc_cidr invalid or missing")
            return
        valid = net.prefixlen == 16 and any(
            net.subnet_of(ipaddress.ip_network(c))
            for c in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        )
        conflicts = any(
            net.overlaps(ipaddress.ip_network(c))
            for c in ("10.244.0.0/16", "10.96.0.0/12")
        )
        self.check(valid and not conflicts, "private VPC /16 vs Kubernetes defaults")
        if self.mode == "hybrid" and "TF_VAR_onprem" in self.cfg:
            spec = json.loads(self.cfg["TF_VAR_onprem"])
            peer = ipaddress.IPv4Network(spec["cidr"])
            self.check(
                peer.prefixlen > 0
                and not net.overlaps(peer)
                and bool(re.fullmatch("tgw-[a-f0-9]+", spec["transit_gateway_id"]))
                and bool(spec["ports"])
                and all(1 <= p <= 65535 for p in spec["ports"]),
                "hybrid route parameters",
            )
        vpcs = self.query("ec2", "describe-vpcs")["Vpcs"]
        overlap = sum(
            any(
                net.overlaps(ipaddress.ip_network(a["CidrBlock"]))
                for a in v["CidrBlockAssociationSet"]
            )
            for v in vpcs
        )
        self.report(
            "WARN" if overlap else "OK",
            f"VPCs={len(vpcs)}, overlapping={overlap}; check reuse and on-prem routes",
        )
        eips = len(self.query("ec2", "describe-addresses")["Addresses"])
        limit = self.quota("L-0263D0A3")
        needed = 1 if self.cfg.get("TF_VAR_bastion_eip_allocation_id") else 2
        self.report(
            "WARN" if eips + needed > limit else "OK",
            f"Elastic IPs {eips}/{limit}; new network needs {needed} additional EIP(s)",
        )

    def quota(self, code):
        return int(
            self.query(
                "service-quotas",
                "get-service-quota",
                "--service-code",
                "ec2",
                "--quota-code",
                code,
            )["Quota"]["Value"]
        )

    def image(self):
        ami = self.cfg.get("TF_VAR_ami_id")
        if not ami:
            self.report("FAIL", "TF_VAR_ami_id missing")
            if not self.suggest:
                return
        elif not re.fullmatch("ami-[a-f0-9]{8,17}", ami):
            self.report("FAIL", "TF_VAR_ami_id invalid")
            return
        images = self.query(
            "ec2",
            "describe-images",
            "--owners",
            CANONICAL,
            "--filters",
            "Name=name,Values=" + NOBLE + "*",
            "Name=architecture,Values=x86_64",
            "Name=state,Values=available",
            "Name=virtualization-type,Values=hvm",
            *(["--image-ids", ami] if ami else []),
        )["Images"]
        if ami or not images:
            self.check(bool(images), "Canonical Ubuntu Noble 24.04 AMD64")
        else:
            self.report(
                "INFO",
                "Noble candidate TF_VAR_ami_id="
                + max(images, key=lambda i: i["CreationDate"])["ImageId"]
                + " (not applied)",
            )

    def keys(self):
        key = self.cfg.get("TF_VAR_key_name")
        if not key:
            self.report("FAIL", "TF_VAR_key_name missing")
        names = [
            k["KeyName"] for k in self.query("ec2", "describe-key-pairs")["KeyPairs"]
        ]
        if key:
            self.check(key in names, "EC2 key pair exists")
        elif self.suggest:
            self.report(
                "INFO",
                "Key pairs: " + json.dumps(names[:10]) + f" ({len(names)} total)",
            )

    def admin(self):
        if self.no_bastion:
            self.report(
                "INFO", "Bastion skipped. Private hosts need a separate access route."
            )
            return
        value = self.cfg.get("TF_VAR_admin_cidr", "")
        try:
            net = ipaddress.IPv4Network(value)
            valid = (
                value.endswith("/32")
                and net.network_address.is_global
                and not net.network_address.is_multicast
            )
        except ValueError:
            valid = False
        self.report(
            "OK" if valid else ("FAIL" if self.mode == "bastion" else "WARN"),
            "bastion TF_VAR_admin_cidr public IPv4 /32"
            + ("" if valid else " missing or invalid"),
        )

    def capacity(self):
        counts = Counter()
        if self.mode == "cloud":
            types_by_role = cloud_types(self.cfg)
            for role, n in {
                "controlplane": 1,
                "workers": 4,
                "primary": 1,
                "replicas": 2,
                "kafka": 3,
            }.items():
                counts[types_by_role[role]] += n
        else:
            counts["t3a.micro" if self.mode == "bastion" else "m5a.xlarge"] = 1
        az = self.cfg.get("TF_VAR_az", "")
        if az.startswith(REGION):

            def offerings():
                available = self.query(
                    "ec2",
                    "describe-instance-type-offerings",
                    "--location-type",
                    "availability-zone",
                    "--filters",
                    "Name=location,Values=" + az,
                    "Name=instance-type,Values=" + ",".join(counts),
                )["InstanceTypeOfferings"]
                missing = set(counts) - {i["InstanceType"] for i in available}
                self.check(
                    not missing,
                    f"{az} offerings: "
                    + ",".join(sorted(counts))
                    + " missing="
                    + str(sorted(missing)),
                )

            self.attempt("AZ offerings", offerings)
        if not all(map(standard, counts)):
            self.report("UNKNOWN", "non-Standard instance family")
            return
        limit = self.quota("L-1216C47A")
        active = self.query(
            "ec2",
            "describe-instances",
            "--filters",
            "Name=instance-state-name,Values=running,pending",
        )["Reservations"]
        used = used_vcpus(active)
        unused = Counter()
        for r in self.query(
            "ec2",
            "describe-capacity-reservations",
            "--filters",
            "Name=state,Values=active",
        )["CapacityReservations"]:
            if standard(r["InstanceType"]):
                unused[r["InstanceType"]] += r["AvailableInstanceCount"]
        types = self.query(
            "ec2",
            "describe-instance-types",
            "--instance-types",
            *sorted(set(counts) | set(unused)),
        )["InstanceTypes"]
        cpu = {t["InstanceType"]: t["VCpuInfo"]["DefaultVCpus"] for t in types}
        used += sum(cpu[k] * n for k, n in unused.items())
        need = sum(cpu[k] * n for k, n in counts.items())
        self.check(
            limit - used >= need,
            f"Standard vCPU limit={limit}, estimated used={used}, remaining={limit - used}, new {self.mode}={need} ({counts.total()} EC2)",
        )
        if self.mode != "bastion" and not self.no_bastion:
            self.report(
                "INFO" if limit - used >= need + 2 else "WARN",
                f"with new t3a.micro bastion: {need + 2} vCPU",
            )

    def power_actions(self):
        if self.mode not in COMPUTE:
            return ""
        actions = (
            "" if self.no_bastion else " ec2:AssociateAddress ec2:DisassociateAddress"
        )
        try:
            power = check_config(self.cfg.get("TF_VAR_hybrid_power"), self.account)
        except ValueError:
            self.report("FAIL", "Invalid TF_VAR_hybrid_power")
            return actions
        dedicated = power.get("dedicated_bastion", False)
        if dedicated and (self.mode == "cloud" or self.no_bastion):
            self.report(
                "FAIL", "Dedicated hybrid bastion conflicts with Cloud or --no-bastion"
            )
        if power and (self.mode == "hybrid" or dedicated):
            self.report(
                "OK", f"Hybrid guard configured for {power['max_minutes']} minutes"
            )
            actions += (
                " iam:CreateRole iam:TagRole iam:PassRole iam:PutRolePolicy iam:DeleteRolePolicy iam:DeleteRole"
                " lambda:CreateFunction lambda:UpdateFunctionCode lambda:UpdateFunctionConfiguration"
                " lambda:AddPermission lambda:RemovePermission lambda:DeleteFunction lambda:TagResource"
                " events:PutRule events:PutTargets events:RemoveTargets events:DeleteRule events:TagResource"
                " logs:CreateLogGroup logs:PutRetentionPolicy logs:DeleteLogGroup logs:TagResource"
            )
        return actions

    def permissions(self, arn):
        power_actions = self.power_actions()
        if not arn.startswith("arn:aws:iam::" + self.account + ":user/"):
            self.report(
                "UNKNOWN", "IAM simulation requires an IAM user in this profile"
            )
            return
        groups = {"cloud": list(ACTIONS), "hybrid": ["network"]}.get(
            self.mode, [self.mode]
        )
        actions = " ".join(ACTIONS.get(group, "") for group in groups) + power_actions
        if self.mode in COMPUTE:
            actions += " ec2:RunInstances ec2:TerminateInstances ec2:CreateTags ec2:CreateVolume ec2:AttachVolume ec2:DeleteVolume"
        if self.mode in ("cloud", "storage", "oidc", "identity"):
            actions += " s3:ListBucket s3:GetBucketLocation"
        result = self.query(
            "iam",
            "simulate-principal-policy",
            "--policy-source-arn",
            arn,
            "--action-names",
            *sorted(set(actions.split())),
        )["EvaluationResults"]
        if not result:
            raise QueryError("empty simulation")
        for status in ("allowed", "implicitDeny", "explicitDeny"):
            names = [i["EvalActionName"] for i in result if i["EvalDecision"] == status]
            if names:
                self.report(
                    {"allowed": "OK", "implicitDeny": "WARN", "explicitDeny": "DENIED"}[
                        status
                    ],
                    f"IAM sample {status}: {len(names)}"
                    + (" " + ", ".join(names) if status != "allowed" else ""),
                )

    def verified_caller(self):
        if not self.profile or not re.fullmatch(r"\d{12}", self.account):
            self.report("FAIL", "AWS_PROFILE or TF_VAR_account_id missing/invalid")
            return
        caller = self.attempt("STS", lambda: self.query("sts", "get-caller-identity"))
        if not caller:
            return
        match = caller.get("Account") == self.account
        self.check(
            match,
            f"AWS_PROFILE={self.profile} region={REGION} account "
            + ("matches" if match else "mismatch; stopping"),
        )
        return caller if match else None

    def availability_zone(self):
        az = self.cfg.get("TF_VAR_az", "")
        if not re.fullmatch(REGION + "[a-z]", az):
            self.report("FAIL", "TF_VAR_az missing or invalid")
        else:
            self.attempt(
                "AZ",
                lambda: self.check(
                    any(
                        z["State"] == "available"
                        for z in self.query(
                            "ec2", "describe-availability-zones", "--zone-names", az
                        )["AvailabilityZones"]
                    ),
                    az + " available",
                ),
            )

    def storage_checks(self):
        if self.mode == "cloud" and "TF_VAR_data_bucket" not in self.cfg:
            self.report("WARN", "TF_VAR_data_bucket omitted; S3 integration disabled")
        elif self.mode in ("cloud", "storage", "oidc", "identity"):
            self.attempt("data bucket", self.bucket)
        if self.mode in ("cloud", "storage"):
            self.attempt("pgBackRest bucket", self.backup_bucket)

    def run(self):
        self.tools()
        caller = self.verified_caller()
        if not caller or not self.local_state():
            return
        self.storage_checks()
        if self.mode == "identity":
            for key in ("TF_VAR_identity_services", "TF_VAR_identity_scope"):
                self.check(bool(self.cfg.get(key)), key + " provided")
        if self.mode in COMPUTE | {"network"}:
            self.availability_zone()
            self.attempt("network", self.network)
        if self.mode in COMPUTE:
            for method in (self.admin, self.keys, self.image, self.capacity):
                self.attempt(method.__name__, method)
        self.attempt("IAM policy simulation", lambda: self.permissions(caller["Arn"]))

    def exit_code(self):
        return (
            1
            if self.counts["FAIL"]
            else 2
            if self.counts["UNKNOWN"] + self.counts["DENIED"]
            else 0
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.set_defaults(action="doctor")
    parser.add_argument("--mode", choices=MODES, default="cloud")
    parser.add_argument(
        "--size", choices=["small"], help="Cloud deployment test sizing"
    )
    parser.add_argument(
        "--suggest", action="store_true", help="Show missing AMI and EC2 key names"
    )
    parser.add_argument(
        "--no-bastion",
        action="store_true",
        help="Skip bastion checks for a Cloud or Hybrid trial",
    )
    args = parser.parse_args()
    if args.no_bastion and args.mode not in ("cloud", "hybrid"):
        parser.error("--no-bastion requires cloud or hybrid")
    try:
        config = settings(Path(".env"), os.environ)
    except (OSError, ValueError):
        sys.exit("[FAIL] Cannot parse .env literal assignments")
    select_size(args, config)
    doctor = Doctor(args.mode, config, args.suggest, args.no_bastion)
    doctor.run()
    print("Summary", dict(doctor.counts))
    return doctor.exit_code()


if __name__ == "__main__":
    sys.exit(main())
