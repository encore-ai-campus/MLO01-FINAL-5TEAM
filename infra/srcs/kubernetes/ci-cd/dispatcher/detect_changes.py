"""Produce a read-only CI/CD plan for two committed repository trees."""

import argparse
import json
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

import yaml


CONFIG = Path(__file__).with_name("services.yaml")
K8S = "infra/srcs/kubernetes/"


def load_rules(path=CONFIG):
    rules = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(rules, dict) or set(rules) != {"pipelines", "manifests", "checks"}:
        raise ValueError("Expected pipelines, manifests and checks in services.yaml")

    for name, group in rules.items():
        if not isinstance(group, dict) or not all(isinstance(key, str) and key for key in group):
            raise ValueError(f"Expected a mapping of names in {name}")

    def validate_list(values):
        if not isinstance(values, list) or not values or not all(
            isinstance(v, str) and v.strip() for v in values
        ):
            raise ValueError(f"Expected a non-empty list of strings, got {values!r}")

    images = set()
    for name, pipeline in rules["pipelines"].items():
        if not isinstance(pipeline, dict) or set(pipeline) - {"image", "targets", "sources", "shared", "checks"}:
            raise ValueError(f"Unknown rule in {name}")
        image = pipeline["image"]
        if not isinstance(image, str) or not image or image in images:
            raise ValueError(f"Invalid or duplicate image in {name}")
        images.add(image)
        for key in ("targets", "sources"):
            validate_list(pipeline[key])
        for key in ("shared", "checks"):
            if key in pipeline:
                validate_list(pipeline[key])
    if not images:
        raise ValueError("No image pipelines configured")
    for group in ("manifests", "checks"):
        for paths in rules[group].values():
            validate_list(paths)
    return rules


def matches(path, patterns):
    for pattern in patterns:
        if pattern.endswith("/"):
            if path.startswith(pattern):
                return True
        elif path.count("/") == pattern.count("/") and fnmatchcase(path, pattern):
            return True
    return False


def plan(paths, rules, *, bootstrap=False):
    pipelines = rules["pipelines"]
    checks, builds, manifests = set(), set(), set()
    ignored, unmapped = [], []
    files = sorted(set(paths))
    for path in files:
        p = PurePosixPath(path)
        if (
            p.suffix.lower() == ".md"
            or p.name == ".gitignore"
            or path.startswith(("docs/", "infra/docs/", "data-pipeline/docs/", "outputs/rst146/"))
            or path in {"web/coupon-226-results.json", "web/coupon-226-visible.jpg"}
        ):
            ignored.append(path)
            continue

        matched = False
        test_file = p.suffix == ".py" and ("tests" in p.parts or p.name.startswith("test_"))
        for job, spec in pipelines.items():
            source = matches(path, spec["sources"]) or matches(path, spec.get("shared", []))
            if source or matches(path, spec.get("checks", [])):
                checks.add(job)
                matched = True
                if source and not test_file:
                    builds.add(job)

        for check, patterns in rules["checks"].items():
            if matches(path, patterns):
                checks.add(check)
                matched = True
        if path.startswith(K8S):
            for target, patterns in rules["manifests"].items():
                if matches(path[len(K8S):], patterns):
                    manifests.add(target)
                    matched = True
        if not matched:
            unmapped.append(path)

    # Never turn an uncertain comparison into permission to roll out everything.
    review = bootstrap or bool(unmapped)
    if review:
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
                image: pipelines[job]["targets"] for job, image in images.items()
            },
            "manifests": [] if review else sorted(manifests),
        },
    }


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo)


def detect(repo, base, head, rules):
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
    return {
        "base": previous,
        "head": current,
        **plan(paths, rules, bootstrap=previous is None),
    }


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
