"""Read-only review of GitOps proposals. Never publish, merge or run proposal code."""
from copy import deepcopy
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

import yaml

import deployment_policy
import discord_approval as approval


# Settings-only releases must have a matching verification and rollback path.
# Stateful streams need image receipts and checkpoint proof; never fake those for a config diff.
CONFIG_TARGETS = frozenset({
    "frontend", "backend", "cloudflared", "cart-worker", "conversion-request-worker", "mlflow",
})


def config_mode(app, promote):
    if not promote:
        return "review"
    if app not in CONFIG_TARGETS:
        raise ValueError("service requires separate state protection")
    if app not in deployment_policy.CUTOVER_APPS:
        raise ValueError("GitOps handover incomplete: " + app)
    return "sync"


class Strict(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        obj = super().construct_mapping(node, deep)
        if len(obj) != len(node.value) or not all(isinstance(k, str) for k in obj):
            raise ValueError("duplicate or non-string YAML key")
        return obj


def documents(raw):
    return list(yaml.load_all(raw, Loader=Strict))


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          timeout=60).stdout


def snapshot(repo, revision, root):
    data = git(repo, "archive", "--format=tar", revision, "apps", "migration")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for item in archive:
            if item.isdir():
                continue
            if (not item.isfile() or not re.fullmatch(r"(apps|migration)/[a-zA-Z0-9_./-]+", item.name)
                    or ".." in item.name.split("/") or item.size > 2_000_000):
                raise ValueError("unsafe GitOps file")
            path = root / item.name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as target:
                target.write(archive.extractfile(item).read())


def inspect_source(path, old, new):
    if not old.is_file() or not new.is_file():
        raise ValueError("only existing settings may change")
    before, after = (documents(p.read_bytes()) for p in (old, new))
    if not after or any(not isinstance(d, dict) for d in after):
        raise ValueError("invalid YAML document")
    if path.endswith("/kustomization.yaml"):
        if len(after) != 1 or len(before) != 1:
            raise ValueError("invalid kustomization")
        # Never let a proposal add remote resources, plugins or new file references.
        for docs in (before, after):
            for entry in docs[0].get("configMapGenerator", []):
                if "literals" in entry:
                    keys = []
                    for literal in entry["literals"]:
                        key, sep, value = literal.partition("=")
                        if not sep or not value or key in keys:
                            raise ValueError("invalid ConfigMap literal")
                        keys.append(key)
                    entry["literals"] = keys
        if before != after:
            raise ValueError("Kustomize structure and keys must stay fixed")
    elif "/config/" in path:
        if len(after) != 1 or "static_resources" not in after[0]:
            raise ValueError("invalid Envoy configuration")
    elif any(d.get("kind") not in {"Deployment", "ConfigMap", "Service",
                                   "HorizontalPodAutoscaler", "PodDisruptionBudget"} for d in after):
        raise ValueError("unsupported resource")


def render(root, path):
    raw = subprocess.run(["kubectl", "kustomize", str(root / path)], capture_output=True,
                         check=True, timeout=45).stdout
    result = {}
    for doc in documents(raw):
        meta = doc["metadata"]
        key = (doc["apiVersion"], doc["kind"], meta.get("namespace", ""), meta["name"])
        if key in result or doc["kind"] == "Secret":
            raise ValueError("duplicate resource or Secret")
        result[key] = doc
    return result, sha256(raw).hexdigest()


def protected(resources):
    # Compare everything except approved tuning fields and generated ConfigMap hashes.
    docs = deepcopy(resources)
    names = {}
    for key in docs:
        if key[1] == "ConfigMap" and re.search(r"-[a-z0-9]{10}$", key[-1]):
            names[key[-1]] = key[-1][:-11]
    result = {}
    for key, doc in docs.items():
        kind = key[1]
        spec = doc.get("spec", {})
        if kind == "ConfigMap":
            for name, value in doc.get("data", {}).items():
                if key[-1] in {"airflow-worker-release", "airflow-task-release", "replay-template",
                               "day-close-template"} or key[-1].startswith("rec-ranking-selection-"):
                    continue
                if not isinstance(value, str):
                    raise ValueError("ConfigMap data must be strings")
                if not re.search(r"image|commit|digest|sha256|password|token|secret|credential|private.key|\.ya?ml$",
                                 name, re.I) or name == "envoy.yaml":
                    if not value.strip() or re.search(r"BEGIN .*PRIVATE KEY|discord(?:app)?\.com/api/webhooks/", value):
                        raise ValueError("empty or sensitive ConfigMap value")
                    doc["data"][name] = "<review>"
        elif kind == "HorizontalPodAutoscaler":
            low, high = spec.pop("minReplicas"), spec.pop("maxReplicas")
            if type(low) is not int or type(high) is not int or not 2 <= low <= high:
                raise ValueError("invalid HPA range")
        elif kind == "Deployment":
            pod = spec["template"]["spec"]
            for container in pod["containers"]:
                resources = container.get("resources", {})
                for group in ("limits", "requests"):
                    for name, amount in resources.get(group, {}).items():
                        if name in ("cpu", "memory", "ephemeral-storage"):
                            if not re.fullmatch(r"[1-9][0-9]*(?:\.[0-9]+)?(?:m|Ki|Mi|Gi)?", str(amount)):
                                raise ValueError("unsupported resource quantity")
                            resources[group][name] = "<review>"
                for probe in ("livenessProbe", "readinessProbe", "startupProbe"):
                    for field in ("timeoutSeconds", "periodSeconds", "failureThreshold"):
                        value = container.get(probe, {}).pop(field, 1)
                        if type(value) is not int or value < 1:
                            raise ValueError("invalid probe timing")
        # Kustomize rewrites references when a generated ConfigMap changes.
        encoded = json.dumps(doc, sort_keys=True)
        for generated, original in names.items():
            encoded = encoded.replace(json.dumps(generated), json.dumps(original))
        identity = (*key[:-1], names.get(key[-1], key[-1]))
        if identity in result:
            raise ValueError("ambiguous generated name")
        result[identity] = encoded
    return result


def applying():
    return all(os.getenv(key) == "true" for key in (
        "CD_CONFIG_APPLY_ENABLED", "CD_GITOPS_ENABLED", "CD_APPLY_ENABLED", "CD_DISCORD_APPROVAL_ENABLED"))


def review(repo, dev):
    base, head = [git(repo, "rev-parse", "refs/remotes/origin/" + b).decode().strip()
                  for b in ("main", "config-review")]
    git(repo, "merge-base", "--is-ancestor", base, head)
    paths = git(repo, "diff", "--name-only", "--no-renames", "-z", base, head).decode().split("\0")[:-1]
    if not paths or any(not re.fullmatch(r"apps/[\w-]+/(?:config/envoy|[\w-]+)\.yaml", p) for p in paths):
        raise ValueError("expected a settings-only GitOps change")
    modes = git(repo, "diff", "--raw", "--no-renames", base, head).decode().splitlines()
    if any(not line.startswith(":100644 100644 ") for line in modes):
        raise ValueError("file creation, removal or mode change")
    apps = {d["spec"]["source"]["path"]: d["metadata"]["name"]
            for d in documents(Path(__file__).with_name("gitops-main.yaml").read_bytes())}
    promote = applying()
    changes = {}
    with tempfile.TemporaryDirectory() as tmp:
        old, new = Path(tmp)/"old", Path(tmp)/"new"
        snapshot(repo, base, old)
        snapshot(repo, head, new)
        for path in paths:
            inspect_source(path, old/path, new/path)
        for directory in sorted({"/".join(p.split("/")[:2]) for p in paths}):
            if directory not in apps:
                raise ValueError("unknown application")
            before, prior = render(old, directory)
            after, digest = render(new, directory)
            if before == after or protected(before) != protected(after):
                raise ValueError("ineffective or protected change")
            app = apps[directory]
            action = config_mode(app, promote)
            if promote:
                for key, obj in before.items():
                    if key[1] == "ConfigMap" and key in after and obj != after[key]:
                        raise ValueError("fixed ConfigMap requires explicit reload")
                    if key[1] == "ConfigMap" and key not in after:
                        dep, = [v for k, v in after.items() if k[1] == "Deployment" and k[-1] == app]
                        new_names = [k[-1] for k in after if k[1] == "ConfigMap" and k not in before
                                     and k[-1][:-10] == key[-1][:-10]]
                        if len(new_names) != 1 or json.dumps(new_names[0]) not in json.dumps(dep["spec"]["template"]):
                            raise ValueError("missing ConfigMap rollover")
            changes[app] = dict(action=action, images={}, previous=prior, rendered=digest)
    candidate = dict(kind="config-release" if promote else "config-review", commit=dev,
                     gitops_revision=base, proposal=head, paths=paths)
    return candidate, dict(candidate, applications=changes)


def record(repo, dev, out, verify):
    candidate, plan = review(repo, dev)
    for name, value in (("candidate", candidate), ("plan", plan)):
        path = out / (name + ".json")
        data = json.dumps(value, sort_keys=True, indent=2).encode()
        if verify:
            if path.read_bytes() != data:
                raise ValueError("review changed; new approval required")
        else:
            with path.open("xb") as stream:
                stream.write(data)
    if verify:
        approval.verify(out)
        receipt = json.loads((out / "discord-approval.json").read_bytes())
        if (receipt["user_id"] not in approval.approver_ids(os.environ)
                or str(receipt["guild_id"]) != os.environ["CD_DISCORD_GUILD_ID"]
                or str(receipt["channel_id"]) != os.environ["CD_DISCORD_CHANNEL_ID"]):
            raise ValueError("invalid reviewer or channel")
        with (out / "config-approved.json").open("x") as stream:
            json.dump(dict(plan, approval=receipt), stream, sort_keys=True)


if __name__ == "__main__":
    if sys.argv[1:] not in (["prepare"], ["verify"]):
        sys.exit("expected prepare or verify")
    try:
        record(Path(".review.git"), git(".", "rev-parse", "HEAD").decode().strip(),
               approval.OUT, sys.argv[1] == "verify")
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, yaml.YAMLError) as exc:
        sys.exit("GitOps config review blocked: " + type(exc).__name__)
