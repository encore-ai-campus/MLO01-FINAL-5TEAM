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
    for sha in revisions(args.base, args.head):
        row = check(sha, args.out)
        records.append(row)
        print(json.dumps(row), flush=True)
    passed = bool(records) and all(r["passed"] for r in records)
    report = dict(head=args.head, base=args.base, commits=records, passed=passed)
    (args.out / "result.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
