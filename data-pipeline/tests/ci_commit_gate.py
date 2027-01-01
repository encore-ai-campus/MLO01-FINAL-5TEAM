"""Run the team's offline pipeline suite on each committed tree, never the dirty checkout."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time

DISPATCH = Path("infra/srcs/kubernetes/ci-cd/dispatcher/data_checks.py")
# #572 merged this side branch after the data gate was introduced on dev.
LEGACY_INFRA = frozenset({
    "c02c058320882177bfdac314e7184c328b1c146a",
    "29dee5b583c385e2673c31b0e8fb581cd866ab90",
    "3240e9f619789a3b4d63ed226c25b5d9e8a5e0a9",
})


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def revisions(base, head):
    if not re.fullmatch("[0-9a-f]{40}", head) or git("rev-parse", "HEAD") != head:
        raise ValueError("Expected checked out full commit SHA")
    if not base or base == head:
        return [head]
    if not re.fullmatch("[0-9a-f]{40}", base) or git("merge-base", base, head) != base:
        raise ValueError("Expected a reachable ancestor")
    return git("rev-list", "--reverse", "--topo-order", base + ".." + head).splitlines()


def _predates_runner(sha):
    parents = git("show", "-s", "--format=%P", sha).split()
    if len(parents) != 1:
        return False
    parent = parents[0]
    if any(git("ls-tree", rev, "--", DISPATCH.as_posix()) for rev in (sha, parent)):
        return False
    paths = git("diff-tree", "-r", "--no-commit-id", "--no-renames", "--name-only", "-z", parent, sha)
    return bool(paths) and all(path.startswith("infra/") for path in paths.rstrip("\0").split("\0"))


def test_plan(commits, head):
    """Keep every runnable revision, including the merge and the checked-out head."""
    excluded = [sha for sha in commits if sha != head and sha in LEGACY_INFRA and _predates_runner(sha)]
    return [sha for sha in commits if sha not in excluded], excluded


def check(sha, out):
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "src"
        archive = Path(tmp) / "source.tar"
        subprocess.run(["git", "-c", "core.autocrlf=false", "archive", "-o", archive, sha], check=True)
        with tarfile.open(archive) as tar:
            tar.extractall(tree, filter="data")
        env = {k: os.environ[k] for k in ("PATH", "LANG", "SYSTEMROOT", "LD_LIBRARY_PATH") if k in os.environ}
        env.update(HOME=tmp, PYTHONPATH=os.pathsep.join([str(tree), str(tree / "data-pipeline")]),
                   AWS_EC2_METADATA_DISABLED="true", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
        log = out / (sha + ".log")
        with log.open("wb") as stream:
            result = subprocess.run([sys.executable, "-B", DISPATCH, "offline"], cwd=tree,
                                    env=env, stdout=stream, stderr=subprocess.STDOUT, timeout=600)
        lines = log.read_text(encoding="utf8", errors="replace")
        count = re.search(r"^Ran (\d+) tests? in ", lines, re.M)
        n = int(count[1]) if count else 0
        return dict(sha=sha, tests=n, exit_code=result.returncode,
                    seconds=round(time.monotonic()-start, 3),
                    passed=result.returncode == 0 and n > 0 and lines.rstrip().endswith("\nOK"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--head", required=True)
    parser.add_argument("--base")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    records = []
    planned, excluded = test_plan(revisions(args.base, args.head), args.head)
    for sha in excluded:
        print(f"Excluded #572 infra-only history before data_checks.py: {sha}", flush=True)
    for sha in planned:
        row = check(sha, args.out)
        records.append(row)
        print(json.dumps(row), flush=True)
    passed = bool(records) and all(r["passed"] for r in records)
    report = dict(head=args.head, base=args.base, commits=records, passed=passed,
                  excluded_legacy_infra=excluded)
    (args.out / "result.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
