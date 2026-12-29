"""Control-plane helper. Tokens and AWS temporary credentials never enter Ansible."""

import json
import subprocess
import sys
from http.client import HTTPSConnection
from urllib.parse import urlencode
from xml.etree import ElementTree

OWNER = "team5-cloud-identity"
SESSION = "team5-identity-check"


def kubectl(namespace, *args, body=None):
    cmd = ["kubectl", "--kubeconfig=/etc/kubernetes/admin.conf", "--request-timeout=20s"]
    if namespace:
        cmd.extend(["-n", namespace])
    result = subprocess.run([*cmd, *args], input=body, text=True, capture_output=True, timeout=35, check=True)
    return result.stdout.strip()


def read(obj):
    meta = obj["metadata"]
    raw = kubectl(meta.get("namespace"), "get", obj["kind"], meta["name"], "--ignore-not-found", "-o", "json")
    return json.loads(raw) if raw else None


def create(obj):
    kubectl(obj["metadata"].get("namespace"), "create", "-f", "-", body=json.dumps(obj))


def matches(actual, desired):
    meta = actual["metadata"]
    if (meta.get("labels", {}).get("app.kubernetes.io/managed-by") != OWNER
            or meta.get("ownerReferences") or meta.get("deletionTimestamp")
            or meta["name"] != desired["metadata"]["name"]
            or meta.get("namespace") != desired["metadata"].get("namespace")):
        return False
    if desired["kind"] == "ServiceAccount" and (
        actual.get("secrets") or actual.get("imagePullSecrets") or
        "eks.amazonaws.com/role-arn" in meta.get("annotations", {})
    ):
        return False
    return all(actual.get(key) == value for key, value in desired.items() if key != "metadata")


def missing(obj):
    actual = read(obj)
    if actual is None:
        return True
    if not matches(actual, obj):
        raise ValueError("Foreign or changed " + obj["kind"] + " " + obj["metadata"]["name"])
    return False


def reconcile(objects, action):
    pending = [obj for obj in objects if missing(obj)]
    if action == "preflight":
        return False
    if pending and action != "apply":
        raise ValueError("Missing cloud identities. Run the identity playbook before verification.")
    for obj in pending:
        create(obj)
        if missing(obj):
            raise ValueError("Kubernetes did not retain the requested object")
    return bool(pending)


def check_result(sa, xml):
    result = ElementTree.fromstring(xml).find("{*}AssumeRoleWithWebIdentityResult")
    arn = sa["role_arn"].replace(":iam:", ":sts:").replace(":role/", ":assumed-role/")
    subject = f"system:serviceaccount:{sa['namespace']}:{sa['service_account']}"
    if (result is None or result.findtext("{*}AssumedRoleUser/{*}Arn") != arn + "/" + SESSION
            or result.findtext("{*}SubjectFromWebIdentityToken") != subject
            or result.findtext("{*}Audience") != sa["audience"]):
        raise ValueError("Unexpected STS identity for " + sa["service_account"])


def exchange(sa, token):
    # HTTPS POST to a fixed regional STS endpoint. No redirects, disk files or credential fallback.
    body = urlencode(dict(Action="AssumeRoleWithWebIdentity", Version="2011-06-15",
                          RoleArn=sa["role_arn"], RoleSessionName=SESSION,
                          DurationSeconds=900, WebIdentityToken=token))
    connection = HTTPSConnection("sts.ap-northeast-2.amazonaws.com", timeout=15)
    try:
        connection.request("POST", "/", body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"STS HTTP {response.status} for {sa['service_account']}")
        check_result(sa, response.read(65536))
    finally:
        connection.close()


def verify(sa):
    token = kubectl(sa["namespace"], "create", "token", sa["service_account"],
                    "--audience=sts.amazonaws.com", "--duration=10m")
    exchange(sa, token)


def verify_csi(sa):
    if not sa:
        raise ValueError("CSI is not in the approved #430 selection")
    raw = kubectl("kube-system", "get", "deployment", "ebs-csi-controller", "-o", "json")
    spec = json.loads(raw)["spec"]["template"]["spec"]
    plugin, = [c for c in spec["containers"] if c["name"] == "ebs-plugin"]
    env = {entry["name"]: entry.get("value") for entry in plugin["env"]}
    volume, = [v for v in spec["volumes"] if v["name"] == "aws-web-identity"]
    token, = volume["projected"]["sources"]
    mount, = [m for m in plugin["volumeMounts"] if m["name"] == "aws-web-identity"]
    if (spec["serviceAccountName"] != sa["service_account"]
            or env["AWS_ROLE_ARN"] != sa["role_arn"] or env["AWS_WEB_IDENTITY_TOKEN_FILE"] != sa["token_file"]
            or env["AWS_EC2_METADATA_DISABLED"] != "true" or env["AWS_REGION"] != sa["region"]
            or mount["mountPath"] != "/var/run/secrets/aws" or not mount["readOnly"]
            or token != {"serviceAccountToken": dict(path="token", audience=sa["audience"], expirationSeconds=3600)}):
        raise ValueError("Check the #430 patch on the CSI controller")
    verify(sa)


def run(data, action):
    if action == "verify-csi":
        verify_csi(data["csi"])
        return False
    if action not in ("preflight", "apply", "verify"):
        raise ValueError("Invalid identity operation")
    changed = reconcile(data["objects"], action)
    if action == "verify":
        for sa in data["checks"]:
            verify(sa)
    return changed


if __name__ == "__main__":
    try:
        print("changed" if run(json.load(sys.stdin), sys.argv[1]) else "ok")
    except Exception as exc:
        # Neither the Kubernetes error body nor the STS response may be printed.
        sys.exit("Cloud identity check failed: " + (str(exc) if type(exc) is ValueError else type(exc).__name__))
