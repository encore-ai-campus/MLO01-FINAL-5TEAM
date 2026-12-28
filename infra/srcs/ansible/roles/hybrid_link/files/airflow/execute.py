#!/usr/bin/python3
"""SSH forced command. A single request runs one approved DAG task without a daemon."""
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from transfer import SETTINGS, identity, receive, send

# The same four callables as the deployed DAG, without importing the remote dispatch hook.
CALL = """
import json, sys
from mlops.retraining_dag import configured_dag
dag = configured_dag('ml.retraining.recommendation_worker:create_worker')
value = dag.get_task(sys.argv[1]).python_callable(*json.load(sys.stdin))
with open('/opt/airflow/shared/result.json', 'x') as f:
    json.dump(value, f, allow_nan=False)
"""


def execute(request, base, release):
    task, args = request["task"], request["args"]
    folder = base / identity(task, args)
    commit, image = release["gitCommit"], release["image"]
    if (not re.fullmatch("[0-9a-f]{40}", commit)
            or not re.fullmatch(r"seonghyeonjo2/final-project:ml-train-sha-" + commit + "@sha256:[0-9a-f]{64}", image)
            or request["commit"] != commit or args[0].get("code_version", commit) != commit):
        raise ValueError("Mismatch between Airflow and the installed training release")
    if not folder.is_dir() or not request["env"].keys() <= SETTINGS:
        raise ValueError("Missing preparation or unknown training settings")
    env = {
        **request["env"], "HOME": "/tmp", "AIRFLOW_HOME": "/tmp/airflow",
        "AIRFLOW__CORE__LOAD_EXAMPLES": "False", "ML_TRAINING_GIT_COMMIT": commit,
        "ML_SHARED_QUALITY_CHECKER_ROOT": "/opt/mlo/data-pipeline",
        "ML_RETRAINING_OUTPUT_ROOT": "/opt/airflow/shared/retraining",
        "ML_RECOMMENDATION_INPUT_FACTORY": "ml.retraining.service_validation:create_recommendation_inputs",
        "ML_CONVERSION_WORKER_FACTORY": "ml.retraining.conversion_worker:create_worker",
    }
    cmd = ["docker", "run", "--rm", "-i", "--pull=never", "--network=none",
           "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
           "--user", f"{os.getuid()}:{os.getgid()}", "--tmpfs", "/tmp:rw,nosuid,nodev",
           "-v", f"{base}:/opt/airflow/shared"]
    for name, value in env.items():
        cmd.extend(["-e", name + "=" + value])
    # Do not let container stdout interfere with the binary SSH response.
    proc = subprocess.run([*cmd, image, "python", "-B", "-c", CALL, task],
                          input=json.dumps(args, allow_nan=False).encode(), stdout=sys.stderr)
    if proc.returncode:
        raise RuntimeError(f"Training task {task} failed with status {proc.returncode}")
    result = json.loads((base / "result.json").read_text())
    outputs = ("candidate", "candidate-id.json") if task.endswith(".train") else ("comparison.json", "evaluation")
    files = []
    for name in (*outputs, "resources"):
        path = folder / name
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files.extend(p for p in path.rglob("*") if p.is_file())
    return {"task": task, "run": args[0]["run_id"], "commit": commit, "result": result}, files


def main():
    if os.environ.get("SSH_ORIGINAL_COMMAND"):
        raise ValueError("This account accepts a single training request on stdin only")
    release = json.loads(Path("/etc/hybrid-training.json").read_text())
    with Path("/etc/hybrid-training.json").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with TemporaryDirectory(prefix="hybrid-", dir="/var/tmp") as tmp:
            base = Path(tmp)
            request = receive(sys.stdin.buffer, base)
            info, files = execute(request, base, release)
            send(sys.stdout.buffer, info, base, files)


if __name__ == "__main__":
    main()
