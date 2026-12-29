"""Prepare a version-guarded #283 ConfigMap merge patch offline. No cluster access."""
import argparse
import ast
import json
from dataclasses import dataclass
from pathlib import Path
import re

SHARED = "/opt/airflow/shared"
OUTPUT = SHARED + "/retraining/283-1218"
WORKER = "training-worker-283.yaml"
TRAINING = "common_model_retraining_283_1218.py"
REPLAY = "replay_automation_283_1218.py"
END = {10: "2019-12-03T02:00:00+00:00", 15: "2019-12-04T03:00:00+00:00"}
OLD_WINDOW = "schedule.first + timedelta(hours=6, minutes=30)"
OLD_RUN = "nov-full-20261212"


@dataclass(frozen=True)
class Settings:
    run: str
    speed: int
    commit: str
    digest: str
    daily_image: str

    def __post_init__(self):
        if not re.fullmatch("[a-z0-9-]{1,63}", self.run) or self.run == OLD_RUN:
            raise ValueError("Expected a new trial ID")
        if self.speed not in END:
            raise ValueError("Expected speed 10 or 15")

    @property
    def export(self):
        return f"retraining/exports/{self.run}"

    @property
    def root(self):
        # Keep scoped_path within the protected trial mount, even for publisher inputs.
        return f"{OUTPUT}/exports/{self.run}"

    @property
    def output(self):
        return f"retraining/283-1218/runs/{self.run}"


def layout(settings):
    """Reviewable PVC-relative preparation plan. Never create or chmod a live path."""
    return {
        "claim": "airflow-shared", "run": settings.run, "workerGroup": 1000,
        "directories": {
            settings.export: {"owner": "publisher", "mode": "2750"},
            settings.export + "/_ml": {"owner": "worker", "mode": "2700"},
            settings.export + "/relations": {"owner": "publisher", "mode": "3770"},
            settings.output: {"owner": "worker", "mode": "2700"},
            settings.output + "/exports/" + settings.run: {"owner": "worker", "mode": "2700"},
        },
        "publisherFiles": [settings.export + "/" + name + suffix
                           for name in ("data.json", "policy.json") for suffix in ("", ".sha256")],
        "publisherFileMode": "0640", "existingRelationDirectoryMode": "0550",
    }


def _image(base, release, settings):
    repo = base["image"].split("@")[0].rsplit(":", 1)[0]
    expected = f"{repo}:ml-train-sha-{settings.commit}@{settings.digest}"
    if (release["metadata"]["name"] != "airflow-worker-release"
            or not re.fullmatch(r"[a-f0-9]{40}", settings.commit)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", settings.digest)
            or release["data"]["image"] != expected or release["data"]["gitCommit"] != settings.commit):
        raise ValueError("ML release differs from the approved CI receipt")
    if not re.fullmatch(re.escape(repo) + r":airflow-task-sha-[a-f0-9]{7}@sha256:[a-f0-9]{64}", settings.daily_image):
        raise ValueError("Expected a separate pinned daily task image")
    return expected


def _environment(base, settings):
    variables = {item["name"]: item for item in base["env"]}
    if len(variables) != len(base["env"]) or "ML_REPLAY_MATERIALS_SHA256" in variables:
        raise ValueError("Duplicate settings or fixed inventory checksum")
    if "REPLAY_REDIS_CLOCK_URL" in variables:
        raise ValueError("The trial DAG owns the isolated Redis reference")
    if variables.get("MODEL_BUCKET", {}).get("value") != "team5-replay-283-1218":
        raise ValueError("Expected the isolated bucket")
    path = f"{settings.root}/_ml/{settings.run}/HH/materials.json"
    overrides = dict(REPLAY_RUN_ID=settings.run, REPLAY_FIRST_CUTOFF_UTC="2019-11-27T00:00:00Z",
                     REPLAY_INTERVAL_HOURS="6", ML_REQUIRE_CUTOFF_MANIFESTS="1",
                     ML_TRAINING_GIT_COMMIT=settings.commit, ML_RETRAINING_OUTPUT_ROOT=OUTPUT,
                     ML_REPLAY_CATALOG_ROOT=settings.root, ML_REPLAY_MATERIALS_PATH=path,
                     ML_REPLAY_MATERIALS_SHA256_PATH=path + ".sha256",
                     ML_REPLAY_DATA_PATH=settings.root + "/data.json",
                     ML_REPLAY_POLICY_PATH=settings.root + "/policy.json")
    for key, value in overrides.items():
        if "valueFrom" in variables.get(key, {}):
            raise ValueError(f"Refusing to replace external reference {key}")
        variables[key] = dict(name=key, value=value)
    base["env"] = list(variables.values())


def _mounts(spec, base, settings):
    volumes = {v["name"]: v for v in spec["volumes"]}
    mounts = {m["mountPath"]: m for m in base["volumeMounts"]}
    if len(mounts) != len(base["volumeMounts"]) or len(volumes) != len(spec["volumes"]):
        raise ValueError("Duplicate volume or mount")
    shared = mounts[SHARED]["name"]
    output = mounts[OUTPUT]
    claims = [v for v in volumes.values() if v.get("persistentVolumeClaim", {}).get("claimName") == "airflow-shared"]
    if (len(claims) != 1 or claims[0]["name"] != shared or mounts[SHARED].get("subPath")
            or not mounts[SHARED].get("readOnly") or output["name"] != shared
            or output.get("readOnly") or output["subPath"] != "retraining/283-1218"):
        raise ValueError("Unexpected trial output or shared PVC")
    dags = volumes[mounts["/opt/team-dags"]["name"]]["configMap"]
    if dags["name"] != "airflow-dag" or "items" in dags or not mounts["/opt/team-dags"].get("readOnly"):
        raise ValueError("Trial DAGs must be visible to the worker")
    for path, mount in mounts.items():
        if path.startswith(OUTPUT + "/") or "subPathExpr" in mount:
            raise ValueError("Ambiguous trial overlay")
        if mount["name"] == shared and path != OUTPUT and not mount.get("readOnly"):
            if not mount.get("subPath", "").startswith("logs/"):
                raise ValueError("Unexpected writable shared mount")
    output["subPath"] = settings.output
    base["volumeMounts"].append(dict(name=shared, mountPath=settings.root, subPath=settings.export, readOnly=True))
    return shared


def _prefix(source, settings):
    # Retain site-specific Redis/S3 checks, daily secrets and the isolated DAG lookup adapter.
    tree = ast.parse(source)
    triggers = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "TriggerTraining"]
    if len(triggers) != 1 or REPLAY[:-3] not in source:
        raise ValueError("Unsupported rehearsal DAG")
    prefix = "".join(source.splitlines(keepends=True)[:triggers[0].lineno - 1])
    required = ("def replay_services(", "def worker(", "class TrialTrainingTaskInstance", "TRIAL_TRAINING_DAG",
                TRAINING[:-3], "redis.replay-283-1218.svc.cluster.local", "replay-283-1218-redis",
                "team5-replay-283-1218", "REPLAY_RUN_ID", "current_run !=")
    if not all(token in prefix for token in required) or any(isinstance(n, ast.With) for n in ast.parse(prefix).body):
        raise ValueError("Missing trial isolation or unexpected DAG definition")
    if prefix.count(OLD_RUN) != 2 or prefix.count(OLD_WINDOW) != 1:
        raise ValueError("Review the existing rehearsal schedule before changing it")
    return prefix.replace(OLD_RUN, settings.run).replace(OLD_WINDOW, "TRIAL_END")


def _dag(source, settings, shared, base):
    prefix = _prefix(source, settings)
    template_keys = sorted(item["name"] for item in base["env"])
    constants = (f"TRIAL_END = datetime.fromisoformat({END[settings.speed]!r})\n"
                 f"DAILY_IMAGE = {settings.daily_image!r}\n"
                 f"CATALOG = {settings.root!r}\nEXPORT = {settings.export!r}\nSHARED_VOLUME = {shared!r}\n"
                 f"TEMPLATE_KEYS = {template_keys!r}\n")
    code = prefix + constants + Path(__file__).with_name("trial_283_dag.py.in").read_text(encoding="utf-8")
    compile(code, REPLAY, "exec")
    return code


def prepare(snapshot, release, settings):
    """Return only the two changed data keys. Never copy other ConfigMap values into a patch."""
    metadata = snapshot["metadata"]
    if metadata["name"] != "airflow-dag" or not metadata.get("resourceVersion"):
        raise ValueError("Expected a versioned airflow-dag snapshot")
    data = snapshot["data"]
    if TRAINING[:-3] not in data[TRAINING] or "/opt/team-dags/" + WORKER not in data[TRAINING]:
        raise ValueError("Trial training no longer references the expected template")
    pod = json.loads(data[WORKER])
    spec = pod["spec"]
    if pod["kind"] != "Pod" or len(spec["containers"]) != 1 or spec["containers"][0]["name"] != "base":
        raise ValueError("Unexpected worker structure")
    base = spec["containers"][0]
    base["image"] = _image(base, release, settings)
    _environment(base, settings)
    shared = _mounts(spec, base, settings)
    return {"metadata": {key: metadata[key] for key in ("name", "resourceVersion")},
            "data": {WORKER: json.dumps(pod, indent=2), REPLAY: _dag(data[REPLAY], settings, shared, base)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("snapshot", "release", "output"):
        parser.add_argument(name, type=Path)
    for name in ("run", "commit", "digest", "daily-image"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--speed", type=int, choices=END, required=True)
    args = parser.parse_args()
    settings = Settings(args.run, args.speed, args.commit, args.digest, args.daily_image)
    patch = prepare(json.loads(args.snapshot.read_bytes()), json.loads(args.release.read_bytes()), settings)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({"storage": layout(settings), "mergePatch": patch}, stream, indent=2)


if __name__ == "__main__":
    main()
