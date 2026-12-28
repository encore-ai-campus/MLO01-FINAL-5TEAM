"""SSH transport mounted only in hybrid train and compare pods."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from hybrid_inputs import input_paths
from hybrid_transfer import SETTINGS, digest, identity, receive, send

SHARED = Path("/opt/airflow/shared")
SECRET = Path("/run/hybrid-ssh")


def restore(staging, root, task, args, reply, commit):
    """Validate the complete answer before publishing candidate/evaluation directories."""
    rel = identity(task, args)
    folder = staging / rel
    dest = root / rel
    model, stage = task.split(".")
    context = args[0]
    if (reply["task"], reply["run"], reply["commit"]) != (task, context["run_id"], commit):
        raise ValueError("Response belongs to a different run, task or release")
    result = reply["result"]
    version = json.loads((dest / "publication.json").read_text())["deploy_version"]
    if stage == "train":
        if version != result or version == context["current_version"]:
            raise ValueError("Unexpected trained version")
        required = ["candidate/ranker.txt", "candidate/training.json", "candidate-id.json"] if model == "rec_model" else [
            "candidate/logistic.json", "candidate/report.json", "candidate/files.json"]
    else:
        if (args[1] != version or result["candidate"] != version
                or result["decision"] not in ("candidate", "keep", "defer")):
            raise ValueError("Comparison belongs to a different candidate")
        required = ["comparison.json"]
        report = json.loads((folder / "comparison.json").read_text())
        if model == "conversion_model":
            report = report["report"]
        else:
            required.extend(["evaluation/report.json", "evaluation/verification.json"])
        if (report["run_id"], report["candidate_version"], report["current_version"]) != (
                context["run_id"], version, context["current_version"]):
            raise ValueError("Comparison evidence mismatch")
    if not all((folder / name).is_file() and (folder / name).stat().st_size for name in required):
        raise ValueError("Missing output from remote training")
    names = {name.split("/")[0] for name in required}
    # Retries may reuse a complete, identical output. Never mix two different versions.
    for name in names:
        old, new = dest / name, folder / name
        if old.exists():
            if old.is_dir() != new.is_dir():
                raise ValueError("Output type changed")
            if old.is_dir():
                if {p.relative_to(old) for p in old.rglob("*")} != {p.relative_to(new) for p in new.rglob("*")}:
                    raise ValueError("Output set changed")
            for path in (new.rglob("*") if new.is_dir() else [new]):
                if path.is_file() and digest(path) != digest(dest / path.relative_to(folder)):
                    raise ValueError("Existing output differs from remote result")
    for name in sorted(names):
        if not (dest / name).exists():
            (folder / name).rename(dest / name)
    for record in (folder / "resources").glob("*.json"):
        target = dest / "resources" / record.name
        target.parent.mkdir(exist_ok=True)
        if not target.exists():
            record.rename(target)
    return result


def dispatch(task, args):
    identity(task, args)
    if any(value and "_RESUME_" in key and key.startswith("ML_") for key, value in os.environ.items()):
        raise ValueError("Saved-run recovery must use the local path")
    if os.getenv("ML_FEATURE_TRIAL_RUN_ID"):
        raise ValueError("Isolated feature trials must use the local path")
    if not all((SECRET / name).is_file() for name in ("config", "known_hosts", "id_ed25519")):
        raise RuntimeError("Airflow hybrid SSH Secret is missing or incomplete")
    commit = os.environ["ML_TRAINING_GIT_COMMIT"]
    request = {"task": task, "args": args, "commit": commit,
               "env": {k: os.environ[k] for k in SETTINGS if k in os.environ}}
    paths = input_paths(SHARED, args[0], os.environ)
    with TemporaryDirectory() as private, TemporaryDirectory(dir=SHARED, prefix=".hybrid-") as staging:
        for name in ("config", "known_hosts", "id_ed25519"):
            key = Path(private) / name
            shutil.copyfile(SECRET / name, key)
            key.chmod(0o600)
        with subprocess.Popen(["ssh", "-T", "-F", "config", "hybrid-execute"], cwd=private,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as ssh:
            try:
                send(ssh.stdin, request, SHARED, paths)
                ssh.stdin.close()
                reply = receive(ssh.stdout, Path(staging))
                if ssh.wait() != 0:
                    raise RuntimeError("Remote execution failed")
            except BrokenPipeError as exc:
                ssh.kill()
                raise RuntimeError("Hybrid SSH transfer interrupted. Check the VM tunnel and dispatch key.") from exc
            except BaseException:
                ssh.kill()
                raise
        return restore(Path(staging), SHARED, task, args, reply, commit)
