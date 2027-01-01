"""Produce a read-only CI/CD plan for two committed repository trees."""

import argparse
import json
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import NamedTuple

import yaml


CONFIG = Path(__file__).with_name("services.yaml")
K8S = "infra/srcs/kubernetes/"


def validate_list(values):
    if not isinstance(values, list) or not values or not all(
        isinstance(v, str) and v.strip() for v in values
    ):
        raise ValueError(f"Expected a non-empty list of strings, got {values!r}")


def validate_target_sources(pipeline):
    if "target_sources" in pipeline:
        scopes = pipeline["target_sources"]
        if not isinstance(scopes, dict) or set(scopes) != set(pipeline["targets"]):
            raise ValueError("Incomplete deployment scopes")
        for patterns in scopes.values():
            validate_list(patterns)


def load_rules(path=CONFIG):
    rules = yaml.safe_load(path.read_text(encoding="utf-8"))
    required = {"pipelines", "manifests", "checks"}
    if not isinstance(rules, dict) or not required <= rules.keys() <= required | {"gitops_separate_review"}:
        raise ValueError("Expected pipelines, manifests and checks in services.yaml")

    for name, group in rules.items():
        if not isinstance(group, dict) or not all(isinstance(key, str) and key for key in group):
            raise ValueError(f"Expected a mapping of names in {name}")

    images = set()
    fields = {"image", "targets", "sources", "shared", "checks", "exclude", "optional_targets", "target_sources"}
    for name, pipeline in rules["pipelines"].items():
        if not isinstance(pipeline, dict) or set(pipeline) - fields:
            raise ValueError(f"Unknown rule in {name}")
        image = pipeline["image"]
        if not isinstance(image, str) or not image or image in images:
            raise ValueError(f"Invalid or duplicate image in {name}")
        images.add(image)
        for key in ("targets", "sources"):
            validate_list(pipeline[key])
        for key in ("shared", "checks", "exclude"):
            if key in pipeline:
                validate_list(pipeline[key])
        validate_target_sources(pipeline)
        optional = pipeline.get("optional_targets", {})
        if not isinstance(optional, dict):
            raise ValueError(f"Invalid optional targets for {name}")
        for target, file in optional.items():
            if (target in pipeline["targets"] or target not in rules["manifests"]
                    or not isinstance(file, str) or not file or not matches(file, rules["manifests"][target])):
                raise ValueError(f"Invalid optional target {target} for {name}")
    if not images:
        raise ValueError("No image pipelines configured")
    for group in ("manifests", "checks"):
        for paths in rules[group].values():
            validate_list(paths)
    validate_review_groups(rules)
    return rules


def validate_review_groups(rules):
    for name, paths in rules.get("gitops_separate_review", {}).items():
        validate_list(paths)
        validate_separate_review(name, paths, rules["manifests"])


def validate_separate_review(name, paths, manifests):
    """Only individually reviewed monitoring inputs can be decoupled from image CD."""
    roots = {
        "discord-notifier": ("discord-notifier/",),
        "monitoring": ("grafana/", "prometheus/", "metrics-server/", "process-exporter/"),
    }
    if name not in roots or name not in manifests:
        raise ValueError("Invalid separate review target: " + name)
    for path in paths:
        parts = PurePosixPath(path)
        if (not path.startswith(roots[name]) or not matches(path, manifests[name])
                or parts.as_posix() != path or ".." in parts.parts
                or any(c in path for c in "*?[]\\") or parts.suffix not in (".py", ".json", ".yaml", ".yml")):
            raise ValueError("Expected an exact monitoring file: " + path)


def matches(path, patterns):
    for pattern in patterns:
        if pattern.endswith("/"):
            if path.startswith(pattern):
                return True
        elif path.count("/") == pattern.count("/") and fnmatchcase(path, pattern):
            return True
    return False


class Selection(NamedTuple):
    """Inputs common to Git-based detection and offline path simulations."""
    full: bool = False
    carry: dict | None = None
    gitops_apps: dict | None = None


def available_targets(pipelines, present, gitops_apps):
    missing = set()
    targets = {}
    for job, spec in pipelines.items():
        targets[job] = list(spec["targets"])
        # Keep the existing replay scope until the live consumer has its own GitOps source.
        live = "live-redis-consumer"
        if live in targets[job] and (gitops_apps or {}).get(live) != "apps/" + live:
            targets[job].remove(live)
        for name, file in spec.get("optional_targets", {}).items():
            # Preserve the shared image receipt. CD holds missing sources separately.
            if gitops_apps is not None and (not gitops_apps or (
                    name in gitops_apps and gitops_apps[name] != "apps/" + PurePosixPath(file).parent.as_posix())):
                raise ValueError("Unregistered GitOps target: " + name)
            if gitops_apps is None and K8S + file not in present:
                missing.add(name)
                continue
            targets[job].append(name)
    return targets, missing


def ignored_path(path):
    p = PurePosixPath(path)
    return (
        p.suffix.lower() == ".md"
        or p.name == ".gitignore"
        or path.startswith(("docs/", "infra/docs/", "data-pipeline/docs/", "outputs/rst146/"))
        or path in {"web/coupon-226-results.json", "web/coupon-226-visible.jpg"}
    )


def match_pipeline(path, pipelines, checks, builds):
    p = PurePosixPath(path)
    matched = False
    test_file = p.suffix == ".py" and ("tests" in p.parts or p.name.startswith("test_"))
    for job, spec in pipelines.items():
        if matches(path, spec.get("exclude", [])):
            continue
        source = matches(path, spec["sources"]) or matches(path, spec.get("shared", []))
        if source or matches(path, spec.get("checks", [])):
            checks.add(job)
            matched = True
            if source and not test_file:
                builds.add(job)
    return matched


def select_path(path, rules, checks, builds, manifests):
    matched = match_pipeline(path, rules["pipelines"], checks, builds)
    for check, patterns in rules["checks"].items():
        if matches(path, patterns):
            checks.add(check)
            matched = True
    if path.startswith(K8S):
        for target, patterns in rules["manifests"].items():
            if matches(path[len(K8S):], patterns):
                manifests.add(target)
                matched = True
    return matched


def carried_jobs(carry, pipelines, targets, available):
    jobs = {spec["image"]: job for job, spec in pipelines.items()}
    selected = set()
    for role, names in carry["images"].items():
        job = jobs.get(role)
        if job is None or not set(names) <= set(targets[job]):
            raise ValueError(f"Pending image targets require review: {role}")
        selected.add(job)
    if not set(carry["manifests"]) <= available:
        raise ValueError("Pending manifest targets require review")
    return selected


def plan(paths, rules, *, bootstrap=False, present=None, **options):
    selection = Selection(**options)
    return select_changes(sorted(set(paths)), rules, bootstrap, present, selection)


def image_scope(job, spec, files, selection, available):
    scopes = spec.get("target_sources")
    if scopes and selection.gitops_apps is None:
        return [name for name in available if name != "live-decision"]
    if not scopes or selection.full:
        return available
    chosen = set((selection.carry or {}).get("images", {}).get(spec["image"], []))
    for path in files:
        builds = set()
        if ignored_path(path):
            continue
        match_pipeline(path, {job: spec}, set(), builds)
        if builds:
            explicit = {name for name, patterns in scopes.items() if matches(path, patterns)}
            chosen.update(explicit or available)
    return [name for name in available if name in chosen]


def select_changes(files, rules, bootstrap, present, selection):
    pipelines = rules["pipelines"]
    checks, builds, manifests = set(), set(), set()
    ignored, unmapped = [], []
    present = set(files) if present is None else present
    targets, missing = available_targets(pipelines, present, selection.gitops_apps)
    for path in files:
        if ignored_path(path):
            ignored.append(path)
        elif not select_path(path, rules, checks, builds, manifests):
            unmapped.append(path)

    if selection.carry:
        jobs = carried_jobs(selection.carry, pipelines, targets, rules["manifests"].keys() - missing)
        checks.update(jobs)
        builds.update(jobs)
        manifests.update(selection.carry["manifests"])

    # Never turn an uncertain comparison into permission to roll out everything.
    review = bootstrap or bool(unmapped)
    if review or selection.full:
        checks.update(pipelines)
        builds.update(pipelines)

    images = {job: pipelines[job]["image"] for job in sorted(builds)}
    return {
        "files": files,
        "ignored": ignored,
        "unmapped": unmapped,
        "review_required": review,
        "ci": {
            "checks": sorted(checks),
            "builds": images,
            "validate_manifests": sorted(manifests),
        },
        "cd_candidates": {
            "images": {} if review else {
                image: image_scope(job, pipelines[job], files, selection, targets[job])
                for job, image in images.items()
            },
            "manifests": [] if review else sorted(manifests - missing),
        },
    }


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo)


def detect(repo, base, head, rules, **options):
    selection = Selection(**options)
    carry = selection.carry

    def resolve(revision):
        return git(repo, "rev-parse", "--verify", "--end-of-options",
                   revision + "^{commit}").decode("ascii").strip()

    current = resolve(head)
    previous = resolve(base) if base is not None else None
    paths = []
    if previous is not None and previous != current:
        # Decompose moves into delete + add so both services are selected.
        diff = git(repo, "diff", "--no-relative", "--no-renames", "--name-only", "-z",
                   previous, current, "--")
        paths = [p.decode("utf-8", "surrogateescape") for p in diff.split(b"\0") if p]
    # A local, untracked #343 file must never enable a release for a different HEAD.
    optional = {K8S + file for spec in rules["pipelines"].values()
                for file in spec.get("optional_targets", {}).values()}
    present = set()
    if optional and selection.gitops_apps is None:
        entries = git(repo, "ls-tree", "-r", "--name-only", "-z", current, "--", *sorted(optional))
        present = {item.decode("utf-8") for item in entries.split(b"\0") if item}
    result = select_changes(sorted(set(paths)), rules, previous is None, present, selection)
    if carry and carry["manifests"]:
        entries = git(repo, "ls-tree", "-r", "--name-only", "-z", current, "--", K8S)
        files = [item.decode("utf-8") for item in entries.split(b"\0") if item]
        result["validate_carried_manifests"] = sorted(
            file for file in files if any(matches(file[len(K8S):], rules["manifests"][name])
                                          for name in carry["manifests"]))
    return {"base": previous, "head": current, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Last successfully processed commit (omit on first run)")
    parser.add_argument("--head", default="HEAD", help="Commit to test")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args()
    try:
        result = detect(args.repo, args.base, args.head, load_rules())
    except (OSError, KeyError, ValueError, yaml.YAMLError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
