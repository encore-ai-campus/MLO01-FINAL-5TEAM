"""Stage an opt-in Airflow GitOps tree without changing the source checkout."""

import argparse
import shutil
from pathlib import Path


def replace_once(text: str, before: str, after: str) -> str:
    if text.count(before) != 1:
        raise ValueError(f"Expected one GitOps anchor: {before!r}")
    return text.replace(before, after, 1)


def _validate_paths(source: Path, destination: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    if (source / "base").exists() or (source / "airflow_local_settings.py").exists():
        raise ValueError("Use a clean Airflow base without a pre-existing local policy")
    if destination.resolve().is_relative_to(source):
        raise ValueError("Stage outside the GitOps source tree")


def render(source: Path, destination: Path, *, preserve_trial_279: bool = False, power: bool = False) -> None:
    source = source.resolve(strict=True)
    _validate_paths(source, destination)
    here = Path(__file__).parent
    dag = "dags/common_model_retraining.py"
    replay = "dags/replay_automation.py"
    staged = {name: (source / name).read_text(encoding="utf-8") for name in (dag, replay)}
    if ("common_model_retraining: DAG = configured_dag(" not in staged[dag]
            or "install(common_model_retraining)" in staged[dag] or "install_hybrid" in staged[dag]):
        raise ValueError("Review common_model_retraining before enabling hybrid execution")
    # Keep Jenkins' three DAG files intact in the base. Only the overlay adds routing.
    staged[dag] += "\n\n" + (here / "routing.py").read_text(encoding="utf-8")
    staged[dag] += "\n\ninstall(common_model_retraining)\n"
    if power:
        staged[dag] += "\n\n" + (here / "power_dag.py").read_text(encoding="utf-8")
        staged[dag] += "\n\ninstall_power(common_model_retraining, location)\n"
    prefix, marker, trigger = staged[replay].partition("class TriggerTraining(TriggerDagRunOperator):")
    if "import os" not in prefix.splitlines() or not marker:
        raise ValueError("Review replay trigger before enabling hybrid execution")
    trigger = replace_once(
        trigger, "        from mlops.replay_training import next_training\n",
        '        mode = os.environ.get("REPLAY_TRAINING_LOCATION", "local")\n'
        '        if mode not in ("local", "hybrid"):\n'
        '            raise ValueError("REPLAY_TRAINING_LOCATION must be local or hybrid")\n'
        '        from mlops.replay_training import next_training\n',
    )
    staged[replay] = prefix + marker + replace_once(
        trigger, '        self.trigger_run_id = spec["run_id"]\n        self.conf = spec\n',
        '        self.trigger_run_id = spec["run_id"]\n'
        '        self.conf = {**spec, "training_location": mode}\n',
    )
    for name, content in staged.items():
        compile(content, name, "exec")
    shutil.copytree(source, destination / "base", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (destination / "dags").mkdir()
    for name, content in staged.items():
        (destination / name).write_text(content, encoding="utf-8", newline="\n")
    for name in ("airflow_local_settings.py", "dispatch.py", "inputs.py", "transfer.py"):
        shutil.copyfile(here / name, destination / name)
    _write_overlay(here, destination, preserve_trial_279, power)


def _write_overlay(here, destination, preserve_trial_279, power):
    overlay = (here / "kustomization.yaml").read_text(encoding="utf-8")
    if power:
        for name in ("power.py", "lifecycle.py"):
            shutil.copyfile(here / name, destination / name)
        marker = "  - name: airflow-hybrid-policy\n"
        overlay = replace_once(overlay, marker,
                               "  - name: airflow-hybrid-power\n"
                               "    options:\n      disableNameSuffixHash: true\n"
                               "    files:\n      - power.py\n      - lifecycle.py\n" + marker)
    if preserve_trial_279:
        # Apply against the known base before the policy adds its own volume.
        patch = ("patches:\n  - path: trial-279.yaml\n"
                 "    target: {group: apps, version: v1, kind: Deployment, name: airflow}\n")
        overlay = replace_once(overlay, "patches:\n", patch)
        shutil.copyfile(here / "trial-279.yaml", destination / "trial-279.yaml")
    (destination / "kustomization.yaml").write_text(overlay, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Existing GitOps apps/airflow directory")
    parser.add_argument("destination", type=Path, help="New directory for local verification or handoff")
    parser.add_argument("--power", action="store_true", help="Manage one training EC2 and VM tunnel per hybrid run")
    parser.add_argument("--preserve-trial-279", action="store_true",
                        help="Retain the existing VM trial DAG, templates and scheduler namespace settings")
    args = parser.parse_args()
    render(args.source, args.destination, preserve_trial_279=args.preserve_trial_279, power=args.power)
