"""Per-invocation Cloud EC2 sizing for the trial runner and doctor."""

import json
import re
from pathlib import Path

CLOUD = Path("environments/cloud")


def select_size(args, cfg):
    if args.size is None:
        return
    if args.mode != "cloud" or args.action not in ("up", "doctor"):
        raise SystemExit("--size small requires Cloud up or doctor")
    try:
        sizes = json.loads((CLOUD / "small.json").read_text(encoding="utf8"))
    except (OSError, ValueError) as exc:
        raise SystemExit("Cannot load environments/cloud/small.json") from exc
    if "TF_VAR_sizes" in cfg:
        print("Overriding TF_VAR_sizes for this command only")
    cfg["TF_VAR_sizes"] = json.dumps(sizes)
    print("Cloud EC2 size=small (deployment test only)")
    for role, size in sizes.items():
        print(f"  {role}: {size['instance_type']} / {size['root_gib']} GiB")


def cloud_types(cfg):
    if "TF_VAR_sizes" in cfg:
        sizes = json.loads(cfg["TF_VAR_sizes"])
        return {role: spec["instance_type"] for role, spec in sizes.items()}
    return dict(
        re.findall(
            r'(\w+)\s*=\s*\{\s*instance_type\s*=\s*"([^"]+)"',
            (CLOUD / "inputs.tf").read_text(encoding="utf8"),
        )
    )
