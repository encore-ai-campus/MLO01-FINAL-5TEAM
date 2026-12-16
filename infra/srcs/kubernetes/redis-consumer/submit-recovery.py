"""Submit one recovery Job only after the existing read-only probe succeeds."""

import hashlib
import json
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen


ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
TEMPLATE = "redis-db0-rebuild-template"
JOB = "redis-db0-rebuild"


def api(resource, body=None):
    namespace = (ACCOUNT / "namespace").read_text().strip()
    url = f"https://kubernetes.default.svc/apis/batch/v1/namespaces/{namespace}/{resource}"
    request = Request(url, data=json.dumps(body).encode() if body else None, headers={
        "Authorization": "Bearer " + (ACCOUNT / "token").read_text().strip(),
        "Content-Type": "application/json",
    })
    with urlopen(request, context=ssl.create_default_context(cafile=str(ACCOUNT / "ca.crt")),
                 timeout=8) as response:
        return json.load(response)


def submit(plan):
    with tempfile.TemporaryDirectory() as directory:
        snapshot = Path(directory) / "plan.json"
        shutil.copyfile(plan, snapshot)
        runner = Path(__file__).with_name("recover-lost-db0.py")
        probe = subprocess.run([sys.executable, str(runner), "--plan", str(snapshot), "--probe"],
                               timeout=30)
        if probe.returncode == 10:
            return
        probe.check_returncode()
        digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()

    template = api("cronjobs/" + TEMPLATE)["spec"]
    if template.get("suspend") is not True:
        raise RuntimeError("Recovery template must be suspended")
    spec = template["jobTemplate"]["spec"]
    container, = spec["template"]["spec"]["containers"]
    container["env"].append({"name": "PLAN_SHA256", "value": digest})
    job = {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": JOB}, "spec": spec}
    try:
        api("jobs", job)
    except HTTPError as exc:
        if exc.code != 409 or json.load(exc).get("reason") != "AlreadyExists":
            raise
        print("Recovery Job already exists")
        return
    print("Submitted", JOB)


if __name__ == "__main__":
    submit(Path(sys.argv[1]))
