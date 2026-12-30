"""Run infra.sh against temporary CLI stand-ins, including interleaved Bash/TTY prompts."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_retirement import ACCOUNT, CSI, ROOT, disk, node

BUCKET = "fixture-shop"
REPO = Path("environments/storage/pgbackrest.json")
BACKUP = json.loads((Path(__file__).resolve().parent / REPO).read_text())["bucket"]
CONTEXT = {"account_id": ACCOUNT, "region": "ap-northeast-2", "bucket": BUCKET}
GRANT = {
    "bucket": BUCKET,
    "distribution_arn": f"arn:aws:cloudfront::{ACCOUNT}:distribution/EDUMMY",
}

AWS = r"""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv
if "get-caller-identity" in args:
    print("123456789012" if "text" in args else '{"Account":"123456789012"}')
elif "get-bucket-location" in args:
    assert args[args.index("--expected-bucket-owner")+1] == "123456789012"
    print('{"LocationConstraint":"ap-northeast-2"}')
elif "describe-volumes" in args:
    data = json.loads(Path("disks").read_text())
    if "attachment.instance-id" in args[-1]:
        data = [v for v in data if v["Attachments"]]
    else:
        data = [v for v in data if v["VolumeId"] == args[-1].split("Values=")[1]]
    print(json.dumps({"Volumes":data}))
elif "delete-volume" in args:
    data = json.loads(Path("disks").read_text())
    assert any(v["VolumeId"] == args[-1] and not v["Attachments"] for v in data)
    Path("disks").write_text(json.dumps([v for v in data if v["VolumeId"] != args[-1]]))
    with open("calls","a") as log: print("delete",args[-1],file=log)
else: sys.exit(90)
"""

TERRAFORM = r"""#!/usr/bin/env python3
import json, sys
from pathlib import Path
arg, cmd = sys.argv[1:3]
root = Path(arg.split("=",1)[1])
staged = root.name.startswith("retire-")
mode = root.name.split("-")[1] if staged else root.name
path = Path("states")/mode/"terraform.tfstate"
if cmd == "init": sys.exit(0)
state = json.loads(path.read_text())
if cmd == "state":
    if state["resources"]: print("fixture")
elif cmd == "output":
    print(json.dumps(state["outputs"]["network"]["value"] if sys.argv[-1]=="network" else state["outputs"]))
elif cmd == "destroy":
    assert not staged and mode in ("cloud","hybrid","bastion","network")
    if mode == "cloud":
        disks = json.loads(Path("disks").read_text())
        for v in disks: v.update(State="available", Attachments=[])
        Path("disks").write_text(json.dumps(disks))
    path.write_text('{"version":4,"resources":[],"outputs":{}}')
    with open("calls","a") as log: print("destroy",mode,file=log)
elif staged:
    plan = root/"review.tfplan"
    if cmd == "plan":
        if "-destroy" in sys.argv:
            assert not (root/"main.tf").exists()
            changes = [dict(type=i["type"],name=i["name"],change={"actions":["delete"]}) for i in state["resources"]]
            step = "destroy"
        elif (root/"purge_override.tf").exists():
            assert mode=="storage" and "oidc_binding" not in state["outputs"]
            changes = [dict(type=i["type"],name=i["name"],change={"actions":["update"],
                "before":{"force_destroy":False},"after":{"force_destroy":True}}) for i in state["resources"]]
            step = "enable-purge"
        else:
            deny = {"Sid":"DenyInsecureTransport", "Effect":"Deny"}
            old = {"Statement":[deny, {"Sid":"ReadOIDCPublicDocuments"}]}
            changes = [dict(type="aws_s3_bucket_policy",name="this",change={"actions":["update"],
                "before":{"policy":json.dumps(old)},"after":{"policy":json.dumps({"Statement":[deny]})}})]
            step = "detach"
        plan.write_text(json.dumps({"step":step,"resource_changes":changes}))
    elif cmd=="show": print(plan.read_text())
    elif cmd=="apply":
        assert sys.argv[-1] == plan.name
        step = json.loads(plan.read_text())["step"]
        if step=="destroy":
            if mode=="storage":
                assert all(i["instances"][0]["attributes"]["force_destroy"] for i in state["resources"])
            state.update(resources=[],outputs={})
        if step=="enable-purge":
            for i in state["resources"]: i["instances"][0]["attributes"]["force_destroy"]=True
        if step=="detach": del state["outputs"]["oidc_binding"]
        path.write_text(json.dumps(state))
        with open("calls","a") as log: print(step,mode,file=log)
    else: sys.exit(91)
else: sys.exit(92)
"""


def resource(kind, name, **attrs):
    return {
        "mode": "managed",
        "type": kind,
        "name": name,
        "instances": [{"attributes": attrs}],
    }


def bucket(name, value):
    return resource(
        "aws_s3_bucket",
        name,
        id=value,
        bucket=value,
        force_destroy=False,
        tags_all={"Project": "mlo430", "Mode": "storage"},
    )


@unittest.skipUnless(
    sys.platform.startswith("linux"), "Linux launcher uses flock and TTY"
)
class RetirementCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".cache")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        for source in [
            Path("infra.sh"),
            *Path("scripts").glob("*.py"),
            *Path("environments").glob("*/*.tf"),
            *Path("environments").glob("*/.terraform.lock.hcl"),
            REPO,
        ]:
            (self.base / source.parent).mkdir(exist_ok=True, parents=True)
            shutil.copyfile(source, self.base / source)
        for name, text in (("aws", AWS), ("terraform", TERRAFORM)):
            cli = self.base / name
            cli.write_text(text)
            cli.chmod(0o700)
        self.states = self.base / "states"
        (self.states / "trials").mkdir(parents=True)
        (self.states / "account_id").write_text(ACCOUNT)
        (self.base / "disks").write_text(json.dumps([disk(ROOT), disk(CSI)]))
        self.log = self.base / "calls"
        self.log.write_text("")

    def state(self, mode, resources, **outputs):
        path = self.states / mode / "terraform.tfstate"
        path.parent.mkdir(exist_ok=True)
        data = {
            "version": 4,
            "resources": resources,
            "outputs": {k: {"value": v} for k, v in outputs.items()},
        }
        path.write_text(json.dumps(data))
        return path

    def cloud(self):
        import hashlib

        cloud = self.state(
            "cloud",
            [resource("aws_instance", "this", **node())],
            storage={"bucket": BUCKET},
        )
        network = self.state(
            "network", [resource("aws_vpc", "this")], network={"id": "fixture"}
        )
        self.trial = self.states / "trials/cloud.json"
        self.trial.write_text(
            json.dumps(
                {
                    p.parent.name: hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in (cloud, network)
                }
            )
        )

    def storage(self, bound=False):
        extra = {"oidc_binding": GRANT} if bound else {}
        return self.state(
            "storage",
            [bucket("this", BUCKET), bucket("pgbackrest", BACKUP)],
            data_bucket=BUCKET,
            **extra,
        )

    def persistent(self):
        self.storage(True)
        self.state(
            "oidc",
            [resource("aws_cloudfront_distribution", "issuer")],
            oidc={**CONTEXT, **GRANT},
        )
        self.state("identity", [resource("aws_iam_role", "service")], binding=CONTEXT)

    def launch(self, *args, answers=(), ok=True):
        env = {
            "PATH": f"{self.base}:/usr/bin:/bin",
            "HOME": str(self.base),
            "TMPDIR": str(self.base),
            "AWS_PROFILE": "fixture",
            "TF_VAR_account_id": ACCOUNT,
            "TF_VAR_data_bucket": BUCKET,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        master, slave = os.openpty()
        try:
            os.write(master, ("\n".join([*answers, "cancel"]) + "\n").encode())
            result = subprocess.run(
                ["bash", "infra.sh", *args],
                cwd=self.base,
                env=env,
                stdin=slave,
                text=True,
                capture_output=True,
                timeout=40,
            )
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(result.returncode == 0, ok, result.stderr + result.stdout)
        return result.stdout

    def test_default_keeps_both_disks_then_ebs_only_removes_them(self):
        self.cloud()
        self.launch("down", answers=["down-cloud", "cloud", "network"])
        self.assertEqual(
            self.log.read_text().splitlines(), ["destroy cloud", "destroy network"]
        )
        saved = self.states / "retained-ebs.json"
        self.assertEqual(set(json.loads(saved.read_text())), {ROOT, CSI})
        self.launch("down", "--mode", "ebs", "--preview")
        self.launch("down", "--mode", "ebs", answers=["delete-ebs-2"])
        self.assertEqual(json.loads(saved.read_text()), {})
        self.assertEqual(json.loads((self.base / "disks").read_text()), [])

    def test_preview_all_makes_no_changes(self):
        self.cloud()
        self.persistent()
        before = {p: p.read_bytes() for p in self.states.rglob("*") if p.is_file()}
        result = self.launch("destroy", "--mode", "all", "--preview")
        self.assertIn("cloud -> network -> ebs -> identity -> oidc -> storage", result)
        self.assertEqual(self.log.read_text(), "")
        self.assertEqual(
            before, {p: p.read_bytes() for p in self.states.rglob("*") if p.is_file()}
        )

    def test_saved_pvc_is_protected_until_workload_is_gone(self):
        self.cloud()
        self.launch("record-ebs", "--preview")
        self.assertFalse((self.states / "retained-ebs.json").exists())
        self.launch("record-ebs")
        (self.base / "disks").write_text(json.dumps([disk(ROOT), disk(CSI, False)]))
        self.launch("down", "--mode", "ebs", answers=["delete-ebs-2"], ok=False)
        self.assertEqual(self.log.read_text(), "")
        self.launch(
            "down",
            "--mode",
            "cloud-all",
            answers=["destroy-cloud-all", "cloud", "network", "delete-ebs-2"],
        )
        self.assertEqual(json.loads((self.base / "disks").read_text()), [])

    def test_all_removes_workload_disks_then_persistent_resources(self):
        self.cloud()
        self.persistent()
        self.launch(
            "down",
            "--mode",
            "all",
            answers=[
                "destroy-all",
                "cloud",
                "network",
                "delete-ebs-2",
                "destroy-identity",
                "detach-storage",
                "destroy-oidc",
                f"erase {BUCKET} {BACKUP}",
                "enable-purge-storage",
                "destroy-storage",
            ],
        )
        self.assertEqual(
            self.log.read_text().splitlines(),
            [
                "destroy cloud",
                "destroy network",
                f"delete {ROOT}",
                f"delete {CSI}",
                "destroy identity",
                "detach storage",
                "destroy oidc",
                "enable-purge storage",
                "destroy storage",
            ],
        )
        self.assertEqual(json.loads(self.trial.read_text()), {})
        self.assertFalse(list((self.base / ".cache").glob("retire-*")))

    def test_iam_and_oidc_are_separate_from_s3(self):
        self.persistent()
        self.launch("down", "--mode", "oidc", ok=False)
        self.launch(
            "destroy", "--mode", "iam", answers=["destroy-identity", "destroy-identity"]
        )
        self.launch(
            "destroy",
            "--mode",
            "oidc",
            answers=["destroy-oidc", "detach-storage", "destroy-oidc"],
        )
        self.assertEqual(
            self.log.read_text().splitlines(),
            ["destroy identity", "detach storage", "destroy oidc"],
        )
        state = json.loads((self.states / "storage/terraform.tfstate").read_text())
        self.assertEqual(len(state["resources"]), 2)
        self.assertNotIn("oidc_binding", state["outputs"])

    def test_s3_requires_explicit_data_confirmation(self):
        path = self.storage()
        before = path.read_bytes()
        self.launch(
            "destroy", "--mode", "s3", answers=["destroy-storage", "no"], ok=False
        )
        self.assertEqual(self.log.read_text(), "")
        self.assertEqual(path.read_bytes(), before)

    def test_cloud_all_leaves_shared_network_and_foundation(self):
        self.cloud()
        self.persistent()
        self.state("hybrid", [resource("aws_security_group", "this")])
        self.launch(
            "down",
            "--mode",
            "cloud-all",
            answers=["destroy-cloud-all", "cloud", "delete-ebs-2"],
        )
        self.assertEqual(
            self.log.read_text().splitlines(),
            ["destroy cloud", f"delete {ROOT}", f"delete {CSI}"],
        )
        self.assertEqual(set(json.loads(self.trial.read_text())), {"network"})
