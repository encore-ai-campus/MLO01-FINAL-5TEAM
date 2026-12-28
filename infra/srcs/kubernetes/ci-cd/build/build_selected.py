"""Resolve changed services in the current checkout and optionally build locally."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
sys.path.insert(0, str(HERE.parent / "dispatcher"))
from detect_changes import detect, git, load_rules


def selected_command(plan, *, build):
    jobs = sorted(plan["ci"]["builds"])
    if not jobs:
        return []
    if build and plan["review_required"]:
        raise ValueError("Missing baseline or unclassified files. Review the plan before building.")
    if build and git(ROOT, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Build the selected Git revision in a clean checkout.")
    if build and git(ROOT, "rev-parse", "HEAD").decode().strip() != plan["head"]:
        raise ValueError("The checked-out commit changed during planning.")
    shell = "sh"
    if os.name == "nt":
        git_bash = Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"
        if git_bash.is_file():
            shell = str(git_bash)
    return [shell, str(HERE / "build.sh"), "build" if build else "print", plan["head"], *jobs]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Last successful Git revision. Without it, only preview is allowed.")
    parser.add_argument("--build", action="store_true", help="Load selected images into the local Docker engine")
    args = parser.parse_args()
    try:
        plan = detect(ROOT, args.base, "HEAD", load_rules())
        command = selected_command(plan, build=args.build)
        if not command:
            print(json.dumps({"head": plan["head"], "target": {}}))
            return
        if plan["review_required"]:
            print("Preview only. Review the baseline and paths:", plan["unmapped"], file=sys.stderr)
        subprocess.run(command, check=True, cwd=ROOT)
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
