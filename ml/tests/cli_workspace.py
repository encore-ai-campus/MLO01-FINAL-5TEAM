"""Run ML command tests with private source and configuration copies."""

import os
from pathlib import Path
import shutil


def cli_workspace(folder):
    """Build a small checkout inside a test's temporary folder, without Git or model data."""
    source = Path(__file__).resolve().parents[2]
    root = Path(folder).resolve() / "repo"
    root.mkdir()
    for pattern in ("ml/**/*.py", "ml/retraining/targets.json",
                    "ml/conversion_model/config/october_training.json",
                    "libs/features/*.py", "scripts/*.py", "data-pipeline/reco/*.py",
                    "data-pipeline/audit_2pct.py"):
        for path in source.glob(pattern):
            relative = path.relative_to(source)
            if "tests" in relative.parts or path.is_symlink():
                continue
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)

    # Preserve dependency directories without importing modules from another checkout.
    paths = [root, root / "data-pipeline"]
    for entry in os.environ.get("PYTHONPATH", "").split(os.pathsep):
        path = Path(entry)
        if path.is_absolute() and not any((path / name).is_dir() for name in ("ml", "libs", "reco", "scripts")):
            paths.append(path)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, paths)), PYTHONDONTWRITEBYTECODE="1")
    return {"cwd": root, "env": env}
