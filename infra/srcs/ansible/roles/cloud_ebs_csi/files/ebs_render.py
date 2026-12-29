"""Render the pinned upstream chart on the Ansible controller. Never contact a kube API."""

import copy
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.request import urlopen

import yaml

CHART = "aws-ebs-csi-driver-2.70.0.tgz"
CHART_URL = "https://github.com/kubernetes-sigs/aws-ebs-csi-driver/releases/download/helm-chart-aws-ebs-csi-driver-2.70.0/"
CHART_SHA = "1e775141a78e546d6f80cc445de1dd1eeafaad9e9a4ecd4d0287ad0d18bc9dd1"
HELM_URL = "https://get.helm.sh/helm-v4.3.3-linux-amd64.tar.gz"
HELM_SHA = "6cdf79e68da335e67f615c89c9ff090ff4733dbfef5ee8fd5f93ffbdd7460656"
OWNER = "team5-cloud-ebs-csi"
NAMESPACE = "kube-system"
CONTROLLER = "ebs-csi-controller"
NODE = "ebs-csi-node"
DRIVER = "ebs.csi.aws.com"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def download(url):
    with urlopen(url, timeout=60) as response:
        require(response.geturl().startswith("https://"), "Expected an HTTPS release")
        return response.read(64 * 1024 * 1024)


def chart(path, folder, offline):
    require(path or not offline, "Supply the pinned cloud_ebs_chart archive for offline validation")
    raw = Path(path).read_bytes() if path else download(CHART_URL + CHART)
    require(hashlib.sha256(raw).hexdigest() == CHART_SHA, "Unexpected EBS CSI chart checksum")
    target = folder / CHART
    target.write_bytes(raw)
    return target


def helm(folder, offline):
    installed = shutil.which("helm")
    if installed:
        return installed
    require(not offline and platform.system() == "Linux" and platform.machine() == "x86_64",
            "Install helm on the Ansible controller for this platform or offline checks")
    raw = download(HELM_URL)
    require(hashlib.sha256(raw).hexdigest() == HELM_SHA, "Unexpected Helm archive checksum")
    target = folder / "helm"
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        target.write_bytes(archive.extractfile("linux-amd64/helm").read())
    target.chmod(0o700)
    return str(target)


def local(argv, obj):
    result = subprocess.run(argv, input=json.dumps(obj), text=True, capture_output=True,
                            env=dict(os.environ, KUBECONFIG=os.devnull), check=True, timeout=60)
    return result.stdout


def expected_patch(sa):
    env = dict(AWS_ROLE_ARN=sa["role_arn"], AWS_WEB_IDENTITY_TOKEN_FILE=sa["token_file"],
               AWS_REGION=sa["region"], AWS_DEFAULT_REGION=sa["region"],
               AWS_STS_REGIONAL_ENDPOINTS="regional", AWS_EC2_METADATA_DISABLED="true")
    mount = dict(name="aws-web-identity", mountPath="/var/run/secrets/aws", readOnly=True)
    plugin = dict(name="ebs-plugin", env=[dict(name=k, value=v) for k, v in env.items()], volumeMounts=[mount])
    token = dict(audience=sa["audience"], expirationSeconds=3600, path="token")
    volume = dict(name=mount["name"], projected={"sources": [{"serviceAccountToken": token}]})
    pod = dict(containers=[plugin], serviceAccountName=sa["service_account"],
               automountServiceAccountToken=True, volumes=[volume])
    return dict(apiVersion="apps/v1", kind="Deployment", metadata=dict(namespace=NAMESPACE, name=CONTROLLER),
                spec=dict(template=dict(spec=pod)))


def validate_patch(patch, sa):
    require(sa and sa["service_account"] == "ebs-csi-controller-sa" and sa["namespace"] == NAMESPACE,
            "Select ebs-csi-controller in #430 identity")
    require(patch == expected_patch(sa), "Unexpected #430 CSI patch fields or role")


def restrict_to_workers(pod, workers):
    affinity = pod.setdefault("affinity", {}).setdefault("nodeAffinity", {})
    required = affinity.setdefault("requiredDuringSchedulingIgnoredDuringExecution", {})
    for term in required.setdefault("nodeSelectorTerms", [{}]):
        term.setdefault("matchExpressions", []).append(
            dict(key="kubernetes.io/hostname", operator="In", values=sorted(workers)))


def merge(controller, patch):
    # Remove optional chart endpoint overrides: only the regional AWS endpoints are intended here.
    patch = copy.deepcopy(patch)
    env = patch["spec"]["template"]["spec"]["containers"][0]["env"]
    env.extend({"name": key, "$patch": "delete"} for key in ("AWS_EC2_ENDPOINT", "AWS_SAGEMAKER_ENDPOINT"))
    cmd = ["kubectl", "patch", "--local", "--type=strategic", "-f", "-", "--patch", json.dumps(patch), "-o", "json"]
    return json.loads(local(cmd, controller))


def validate_stack(objects, sa):
    by_key = {(obj["kind"], obj["metadata"]["name"]): obj for obj in objects}
    require(len(by_key) == len(objects) and ("CSIDriver", DRIVER) in by_key, "Invalid chart resources")
    for name in (CONTROLLER, NODE):
        require(("ServiceAccount", name + "-sa") in by_key, "Missing CSI ServiceAccount")
    controller = by_key[("Deployment", CONTROLLER)]["spec"]["template"]["spec"]
    node = by_key[("DaemonSet", NODE)]["spec"]["template"]["spec"]
    require(node["hostNetwork"] and node["serviceAccountName"] == NODE + "-sa" and
            "--metadata-sources=imds" in node["containers"][0]["args"], "Expected worker IMDSv2 access")
    require(not controller.get("hostNetwork") and controller["serviceAccountName"] == sa["service_account"],
            "Wrong controller account or network")
    plugin, = [c for c in controller["containers"] if c["name"] == "ebs-plugin"]
    expected = expected_patch(sa)["spec"]["template"]["spec"]
    actual = [e for e in plugin["env"] if e["name"].startswith("AWS_")]
    require(len(actual) == 6 and all(e in actual for e in expected["containers"][0]["env"]),
            "Expected only the selected Web Identity environment")
    require(expected["volumes"][0] in controller["volumes"] and
            expected["containers"][0]["volumeMounts"][0] in plugin["volumeMounts"], "Missing token projection")


def render(args, folder):
    sa = args["csi"]
    require(sa, "Select ebs-csi-controller in #430 identity")
    patch = yaml.safe_load((Path(args["directory"]) / "patches/ebs-csi-controller.patch.yaml").read_bytes())
    validate_patch(patch, sa)
    tgz = chart(args["chart"], folder, args["offline"])
    tool = helm(folder, args["offline"])
    values = dict(awsAccessSecret=None, controller=dict(region=sa["region"]),
                  node=dict(enableWindows=False, hostNetwork=True, metadataSources="imds"))
    cmd = [tool, "template", "aws-ebs-csi-driver", str(tgz), "-n", NAMESPACE, "--no-hooks", "--skip-tests",
           "--kube-version", args["version"].lstrip("v"), "-f", "-"]
    objects = []
    for obj in yaml.safe_load_all(local(cmd, values)):
        meta = obj["metadata"]
        require(meta.get("namespace", NAMESPACE) == NAMESPACE and obj["kind"] not in {
            "StorageClass", "PersistentVolumeClaim", "PersistentVolume", "Secret", "Pod", "Job"},
            "Unexpected chart object")
        if obj["kind"] == "Deployment" and meta["name"] == CONTROLLER:
            obj = merge(obj, patch)
        if obj["kind"] in ("Deployment", "DaemonSet"):
            restrict_to_workers(obj["spec"]["template"]["spec"], args["workers"])
        obj["metadata"].setdefault("labels", {})["app.kubernetes.io/managed-by"] = OWNER
        objects.append(obj)
    validate_stack(objects, sa)
    return dict(apiVersion="v1", kind="List", items=objects)


if __name__ == "__main__":
    try:
        with tempfile.TemporaryDirectory(prefix="team5-ebs-") as tmp:
            print(json.dumps(render(json.load(sys.stdin), Path(tmp))))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, yaml.YAMLError) as exc:
        sys.exit("EBS CSI render failed: " + (str(exc) if type(exc) is ValueError else type(exc).__name__))
