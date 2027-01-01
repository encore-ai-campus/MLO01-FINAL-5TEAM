"""Trusted mapping of external code that shadows image files. No cluster access from this CLI."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
import sys
from typing import NamedTuple


ROOT = Path(__file__).resolve().parents[5]


class Mount(NamedTuple):
    app: str
    container: str
    directory: str
    config: str
    files: dict[str, str]


# Keep source paths in the reviewed application checkout, never in an untrusted manifest.
REDIS = "redis-consumer"
LEGACY_IMAGE = "seonghyeonjo2/final-project:data06-sha-38d0e69@sha256:1712f3a3f3062e29b50b933b917472fdd09eba0e35bb06ed6571ffa97aef432c"
LEGACY_DIGEST = "e8a80e59a22ff7e161ccd9f9c47627426e825301877886ba40bab631519a16eb"
WATCHER = "redis-recovery-watcher"
WATCHER_CONFIG = "redis-saved-restart-211-3c0737ca8f39"
# These are verification inputs from the #211 source snapshot, never executed or deployed.
WATCHER_DIR = "infra/srcs/kubernetes/ci-cd/argocd/runtime-sources/" + WATCHER_CONFIG
WATCHER_DIGESTS = {
    "verify-saved-restart.py": "3b74f9db2c41daeabc50b4e90a18c36b5cc93812db8feefb9e14ab6e0968a1b2",
    "partitioned_restart.py": "ec479184bafb45ef9f9940a4bb1ed3c25f92bcc4bd9a55cce1031e05d141d4bb",
}
MOUNTS = {
    "frontend": Mount("frontend", "django", "/app/store", "screen-live-clock-0756393dad8d",
                      {"replay_clock.py": "web/store/replay_clock.py"}),
    "redis-consumer": Mount("redis-consumer", "redis-consumer", "/opt/data06", "nov-full-redis-writes-e8a80e59a2",
                            {"redis_kafka.py": "data-pipeline/data06/redis_kafka.py"}),
    "delta-loader": Mount("delta", "driver", "/opt/data06", "nov-full-delta-event-prune-4baecc647ec9",
                          {name: "data-pipeline/data06/" + name for name in
                           ("refined.py", "delta_memory.py", "feature_history.py")}),
    WATCHER: Mount("redis-consumer", "watcher", "/opt/redis-recovery", WATCHER_CONFIG,
                   {key: f"{WATCHER_DIR}/{key}.txt" for key in ("verify-saved-restart.py", "partitioned_restart.py")}),
}
APPS = {m.app for m in MOUNTS.values()}

# Registration only. Verify the exact external mount, without granting image CD
# or treating the live override as the Delta source in this checkout.
LIVE_REDIS = "live-redis-consumer"
LIVE_HISTORY = "live-history-append-cde0bc478547"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def targets(apps):
    return {dep: spec for dep, spec in MOUNTS.items() if spec.app in apps}


def redis_mode(pod):
    """The old digest must retain its exact mount. New images supply both modules."""
    c, = pod["containers"]
    image = c["image"]
    require(c["name"] == REDIS, "unexpected Redis container")
    require(not any(e["name"] in ("DATA06_REDIS_GROUP_ID", "PYTHONPATH", "PYTHONHOME") for e in c.get("env", [])),
            "unexpected Redis override")
    legacy = image == LEGACY_IMAGE
    if legacy:
        check_mount(REDIS, pod)
    for m in c.get("volumeMounts", []):
        path = PurePosixPath(m["mountPath"])
        if legacy and m["mountPath"] == "/opt/data06/redis_kafka.py":
            continue
        require(path.is_absolute() and ".." not in path.parts and not any(
            (PurePosixPath("/opt/data06") / key).is_relative_to(path) for key in ("redis_kafka.py", "replay_policy.py", "stream.py")),
            "shadowed Redis module")
    if legacy:
        return "legacy"
    require(re.fullmatch(r"seonghyeonjo2/final-project:data06-sha-[0-9a-f]{7}@sha256:[0-9a-f]{64}", image)
            and image.split("@")[1] != LEGACY_IMAGE.split("@")[1] and "-38d0e69@" not in image,
            "unknown Redis image")
    require(not any(v.get("configMap", {}).get("name") == MOUNTS[REDIS].config for v in pod.get("volumes", [])),
            "unexpected legacy Redis volume")
    return "image"


def legacy_digest():
    # The observed fingerprint identifies the pair but cannot authorize it.
    require(os.getenv("CD_REDIS_LEGACY_SHA256") == LEGACY_DIGEST, "Redis rollback source needs review")
    return LEGACY_DIGEST


def check_mount(dep, pod):
    spec = MOUNTS[dep]
    validate_mount(dep, pod, spec, spec.files)


def validate_mount(dep, pod, spec, keys):
    volumes = [v for v in pod.get("volumes", []) if v.get("configMap", {}).get("name") == spec.config]
    require(len(volumes) == 1, dep + ": missing or ambiguous runtime ConfigMap")
    volume = volumes[0]
    ref = volume["configMap"]
    require(set(volume) == {"name", "configMap"} and not ref.get("optional", False)
            and set(ref) <= {"name", "optional", "defaultMode"}, dep + ": redirected runtime volume")
    paths = [spec.directory] if dep == WATCHER else [spec.directory + "/" + key for key in keys]
    expected = [dict(name=volume["name"], mountPath=p, readOnly=True) for p in paths]
    if dep != WATCHER:
        for item in expected:
            item["subPath"] = item["mountPath"].rsplit("/", 1)[1]
    container, = [c for c in pod["containers"] if c["name"] == spec.container]
    mounts = [m for m in container.get("volumeMounts", []) if m["name"] == volume["name"]
              or any(p == m["mountPath"] or p.startswith(m["mountPath"].rstrip("/") + "/")
                     or m["mountPath"].startswith(p + "/") for p in paths)]
    require(len(mounts) == len(expected) and all(m in mounts for m in expected),
            dep + ": unexpected runtime code mount")
    if dep == WATCHER:
        recovery = PurePosixPath("/opt/data06/redis_recovery_ready.py")
        for m in container["volumeMounts"]:
            path = PurePosixPath(m["mountPath"])
            require(path.is_absolute() and ".." not in path.parts and not recovery.is_relative_to(path)
                    and not path.is_relative_to(recovery), "shadowed Redis recovery module")
    others = [c for c in pod["containers"] + pod.get("initContainers", []) if c is not container]
    require(not any(m["name"] == volume["name"] for c in others for m in c.get("volumeMounts", [])),
            dep + ": unexpected runtime code consumer")


def check_inventory(rendered, names, scoped, live_registered):
    if not scoped:
        configs = {m.config for m in MOUNTS.values()}
        if live_registered:
            configs.add(LIVE_HISTORY)
        require(set(names) == configs and len(names) == len(configs),
                "runtime ConfigMap inventory differs")
        return
    for app, docs in rendered.items():
        expected = {m.config for m in targets({app}).values()}
        if app == LIVE_REDIS and live_registered:
            expected.add(LIVE_HISTORY)
        require(expected <= set(names) and len(set(names)) == len(names), "runtime ConfigMap inventory differs")
        for doc in docs:
            pod = doc.get("spec", {}).get("template", {}).get("spec", {})
            for volume in pod.get("volumes", []):
                name = volume.get("configMap", {}).get("name")
                require(name not in names or name in expected, "unreviewed runtime ConfigMap")


def bindings(rendered, rules, *, scoped=False):
    """Validate pinned ConfigMap identities and references without requiring any live evidence."""
    names = rules["externalConfigMaps"].get("runtimeMounts", [])
    if not names and not APPS.intersection(rendered) and LIVE_REDIS not in rendered:
        return {}
    live = LIVE_REDIS in rules.get("applications", {})
    check_inventory(rendered, names, scoped, live)
    needed = {}
    if LIVE_REDIS in rendered:
        require(live and LIVE_HISTORY in names, "unregistered live history")
        doc, = rendered[LIVE_REDIS]
        require(doc["kind"] == "Deployment" and doc["metadata"]["name"] == LIVE_REDIS,
                "unexpected live history owner")
        spec = Mount(LIVE_REDIS, REDIS, "/opt/data06", LIVE_HISTORY, {})
        keys = {"refined.py"}
        validate_mount(LIVE_REDIS, doc["spec"]["template"]["spec"], spec, keys)
        needed["configmap", LIVE_HISTORY, False] = keys
    for dep, spec in targets(rendered).items():
        doc, = [d for d in rendered[spec.app] if d["kind"] == "Deployment" and d["metadata"]["name"] == dep]
        pod = doc["spec"]["template"]["spec"]
        if dep == REDIS:
            if redis_mode(pod) == "image":
                continue
        else:
            check_mount(dep, pod)
        if dep == WATCHER:
            for key in spec.files:
                source_digest(spec, key)
        needed["configmap", spec.config, False] = set(spec.files)
    return needed


def digest(raw):
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def source_digest(spec, key):
    """Use only repository files. Neither a live ConfigMap nor supplied evidence can pin a source."""
    path = ROOT / spec.files[key]
    require(path.is_file() and path.resolve() == path, key + ": missing or redirected runtime source")
    raw = path.read_bytes()
    require(raw.strip(), key + ": empty runtime source")
    expected = digest(raw)
    if spec.config == WATCHER_CONFIG:
        require(expected == WATCHER_DIGESTS.get(key), key + ": missing or changed watcher reference")
    return expected


def snapshot(docs):
    """Extract only fingerprints of the expected UTF-8 source files. Never log object contents."""
    result = {}
    registry = {item.config: item for item in MOUNTS.values()}
    for doc in docs:
        meta = doc["metadata"]
        name = meta["name"]
        require(doc["kind"] == "ConfigMap" and meta.get("namespace", "default") == "default"
                and not meta.get("deletionTimestamp") and name in registry and name not in result,
                "unexpected runtime ConfigMap")
        data = doc["data"]
        require(not doc.get("binaryData") and set(data) == set(registry[name].files),
                name + ": unexpected runtime file set")
        require(all(isinstance(v, str) and v.strip() for v in data.values()), name + ": empty runtime file")
        result[name] = {k: digest(v.encode("utf8")) for k, v in data.items()}
    return result


def verify(apps, hashes, *, redis=None):
    selected = targets(apps)
    if redis == "image":
        selected.pop(REDIS)
    require(isinstance(hashes, dict) and set(hashes) == {m.config for m in selected.values()},
            "missing or unexpected runtime evidence")
    issues = []
    for spec in selected.values():
        values = hashes[spec.config]
        require(isinstance(values, dict) and values.keys() == spec.files.keys(),
                spec.config + ": missing or unexpected runtime files")
        for key in spec.files:
            expected = legacy_digest() if redis == "legacy" and spec.container == REDIS else source_digest(spec, key)
            if values[key] != expected:
                issues.append(key + ": runtime code differs")
    require(not issues, ", ".join(issues))


def live_check(cd, apps):
    """Check the same trusted checkout before and after promotion or restoration."""
    selected = targets(apps)
    if not selected:
        return
    redis = None
    for dep in selected:
        obj = cd.get("deployment", dep)
        require(not obj["metadata"].get("deletionTimestamp"), "runtime deployment is terminating")
        pod = obj["spec"]["template"]["spec"]
        if dep == REDIS:
            redis = redis_mode(pod)
        else:
            check_mount(dep, pod)
    if redis == "image":
        selected.pop(REDIS)
    hashes = snapshot(cd.get("configmap", s.config) for s in selected.values())
    verify(apps, hashes, redis=redis)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate runtime evidence key")
        result[key] = value
    return result


if __name__ == "__main__":
    try:
        bundle = json.load(sys.stdin, object_pairs_hook=unique)
        docs = bundle["items"] if bundle["kind"] == "List" else [bundle]
        print(json.dumps(snapshot(docs), sort_keys=True))
    except (KeyError, TypeError, ValueError, AttributeError):
        sys.exit("Invalid public runtime ConfigMap input")
