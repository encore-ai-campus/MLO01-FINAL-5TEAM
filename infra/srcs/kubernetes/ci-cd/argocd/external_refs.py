"""Check GitOps pod references without copying Secret values to the agent."""
from pathlib import Path
import re
import subprocess
import sys

import yaml

HERE = Path(__file__).resolve().parent
TEMPLATES = {"daily-task.yaml": "Pod", "pod_template_file.yaml": "Pod", "job.yaml": "Job"}
KEYS = 'go-template={{range $k, $v := .data}}{{printf "%s\\n" $k}}{{end}}'
BINARY = '{{range $k, $v := .binaryData}}{{printf "%s\\n" $k}}{{end}}'


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def pods(doc):
    kind = doc["kind"]
    require(doc["metadata"].get("namespace", "default") == "default", "wrong namespace")
    require(kind not in ("Secret", "SecretList", "List"), "unexpected object")
    if kind == "ConfigMap":
        for key, text in doc.get("data", {}).items():
            if key in TEMPLATES:
                inner = yaml.safe_load(text)
                require(inner["kind"] == TEMPLATES[key], "incorrect embedded template")
                yield from pods(inner)
    elif kind == "Pod":
        yield doc["spec"]
    elif kind in ("Deployment", "StatefulSet", "DaemonSet", "Job"):
        yield doc["spec"]["template"]["spec"]
    elif kind == "CronJob":
        yield doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]


def references(pod):
    containers = pod["containers"] + pod.get("initContainers", [])
    for pull in pod.get("imagePullSecrets", []):
        yield "secret", pull["name"], {".dockerconfigjson"}, False
    for container in containers:
        for field, kind in (("configMap", "configmap"), ("secret", "secret")):
            for env in container.get("env", []):
                ref = env.get("valueFrom", {}).get(field + "KeyRef")
                if ref is not None:
                    yield kind, ref["name"], {ref["key"]}, ref.get("optional", False)
            for env in container.get("envFrom", []):
                ref = env.get(field + "Ref")
                if ref is not None:
                    yield kind, ref["name"], set(), ref.get("optional", False)
    for volume in pod.get("volumes", []):
        paths = {m["subPath"] for c in containers for m in c.get("volumeMounts", [])
                 if m["name"] == volume["name"] and m.get("subPath")}
        for source in [volume, *volume.get("projected", {}).get("sources", [])]:
            for field in ("configMap", "secret"):
                if field not in source:
                    continue
                ref = source[field]
                name = ref["secretName" if field == "secret" and source is volume else "name"]
                items = ref.get("items", [])
                keys = {item["key"] for item in items} if items else paths
                if not items and field == "configMap":
                    for container in containers:
                        command = " ".join(container.get("command", []) + container.get("args", []))
                        for mount in container.get("volumeMounts", []):
                            if mount["name"] == volume["name"] and "subPath" not in mount:
                                prefix = re.escape(mount["mountPath"].rstrip("/") + "/")
                                keys = keys | set(re.findall(prefix + r"([a-zA-Z0-9_.-]+)(?=\s|$)", command))
                yield field.lower(), name, keys, ref.get("optional", False)


def requirements(rendered, rules):
    secrets = yaml.safe_load((HERE.parent/"config/contracts.yaml").read_bytes())["secrets"]
    external = [n for group in rules["externalConfigMaps"].values() for n in group]
    owners = {n: app for app, group in rules["configMaps"].items() for n in group}
    require(len(set(external)) == len(external) and not set(external).intersection(owners)
            and len(owners) == sum(map(len, rules["configMaps"].values())), "ambiguous ConfigMap ownership")
    managed = {}
    for app, docs in rendered.items():
        require(docs and app in rules["applications"], "missing or unknown application")
        for doc in docs:
            if doc["kind"] == "ConfigMap":
                name = doc["metadata"]["name"]
                logical = name if name in owners else re.sub("-[a-z0-9]{10}$", "", name)
                require(owners.get(logical) == app and name not in managed, "invalid ConfigMap owner")
                managed[name] = set(doc.get("data", {})) | set(doc.get("binaryData", {}))
    needed = {}
    for app, docs in rendered.items():
        for doc in docs:
            for pod in pods(doc):
                for kind, name, keys, optional in references(pod):
                    require(type(optional) is bool and re.fullmatch("[a-z0-9][a-z0-9.-]*", name)
                            and all(re.fullmatch("[a-zA-Z0-9_.-]+", k) for k in keys), "invalid reference")
                    if kind == "secret":
                        require(name in secrets and keys <= set(secrets[name]), "unknown Secret or Secret key")
                        keys = keys or set(secrets[name])
                    elif name in managed:
                        require(keys <= managed[name], "missing managed ConfigMap key: " + name)
                        continue
                    elif name in owners:
                        require(owners[name] not in rendered, "missing managed ConfigMap: " + name)
                    else:
                        require(name in external, "unregistered ConfigMap: " + name)
                    needed.setdefault((kind, name, optional), set()).update(keys)
    return needed


def verify(needed, lookup):
    cache, warnings = {}, []
    for (kind, name, optional), keys in sorted(needed.items()):
        if (kind, name) not in cache:
            cache[kind, name] = lookup(kind, name)
        actual = cache[kind, name]
        if not actual or not keys <= actual:
            reason = f"{kind}/{name}: missing object or required keys"
            require(optional, reason)
            warnings.append(reason)
    return warnings


def guard(cd, repo, apps, base, revision):
    if not apps:
        return
    try:
        rules = yaml.safe_load(subprocess.check_output(
            ["git", "show", base + ":migration/ownership/sources.yaml"], cwd=repo,
            stderr=subprocess.PIPE, timeout=30))
        rendered = {app: [doc for doc in yaml.safe_load_all(cd.remote(
            "argocd", "app", "manifests", app, "--revision", revision)) if doc is not None] for app in apps}
        require(all(any(True for doc in docs for _ in pods(doc)) for docs in rendered.values()),
                "no workload template found")
        needed = requirements(rendered, rules)

        def lookup(kind, name):
            template = KEYS + (BINARY if kind == "configmap" else "")
            raw = cd.kube("get", kind, name, "--ignore-not-found", "-o", template)
            return set(raw.splitlines())

        warnings = verify(needed, lookup)
    except Exception as exc:
        cd.audit("batch", "reference-blocked", reason=str(exc) if type(exc) is ValueError else type(exc).__name__)
        raise RuntimeError("external reference check failed") from None
    cd.audit("batch", "references-checked", revision=revision, count=len(needed), optional=warnings)


def inventory(root):
    rules = yaml.safe_load((root/"migration/ownership/sources.yaml").read_bytes())
    apps = {doc["metadata"]["name"]: doc["spec"]["source"]["path"]
            for doc in yaml.safe_load_all((HERE/"gitops-main.yaml").read_bytes())}
    require(apps == rules["applications"], "GitOps app paths differ")
    rendered = {}
    for app, directory in apps.items():
        require((root/directory/"kustomization.yaml").is_file(), "missing kustomization: " + app)
        raw = subprocess.check_output(["kubectl", "kustomize", str(root/directory)],
                                      stderr=subprocess.PIPE, timeout=45)
        rendered[app] = list(yaml.safe_load_all(raw))
    return requirements(rendered, rules)


if __name__ == "__main__":
    try:
        refs = inventory(Path(sys.argv[1]))
        for (kind, name, optional), keys in sorted(refs.items()):
            print(kind, name, "optional" if optional else "required", len(keys))
        print("Static references only. Live objects not checked.")
    except Exception as exc:
        sys.exit("Incomplete GitOps inventory: " + (str(exc) if type(exc) is ValueError else type(exc).__name__))
