from unittest.mock import patch
import unittest
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from ml.conversion_model.storage import digest, read_json, write_json
from ml.conversion_model.tests.test_october_training import fixture
from ml.conversion_model.workflows.train_october import DEFAULT_CONFIG, train_october
from ml.retraining.conversion_trial import execute, snapshot_hashes
from ml.retraining.steps import load_targets
from ml.retraining.tests.test_steps import quality, request


class ConversionTrialTest(unittest.TestCase):
    def test_reserved_december_in_all_windows_stops_before_fit(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "source"
            samples = fixture(data)
            config = read_json(DEFAULT_CONFIG)
            spec = {"request": {**request("conversion_model"), "cutoff_utc": "2019-12-01T00:00:00Z",
                                "previous_cutoff_utc": None}, "quality_audit": quality(),
                    "export_sha256": snapshot_hashes(data),
                    "training": {**config, "training_bps": {"logistic": 200}, "validation_bps": 200},
                    "evaluation_period_utc": ["2019-11-20T00:00:00Z", "2019-11-23T00:00:00Z"]}
            from copy import deepcopy
            for window in ("training_period_utc", "validation_period_utc", "evaluation_period_utc"):
                changed = deepcopy(spec)
                target = changed if window == "evaluation_period_utc" else changed["training"]
                target[window] = ["2019-11-30T00:00:00Z", "2019-12-01T00:00:01Z"]
                with self.subTest(window=window), patch("ml.retraining.conversion_trial.fit_logistic") as fit:
                    with self.assertRaisesRegex(ValueError, "reserved December"):
                        execute(changed, data, samples, Path(tmp) / "bad", load_targets())
                    fit.assert_not_called()
            self.assertFalse((Path(tmp) / "bad").exists())

    def test_replay_run_without_team_labels_stops_before_training(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            samples = fixture(source)
            spec = {"request": {**request("conversion_model"), "replay_run_id": "sample-replay"},
                    "quality_audit": quality(), "export_sha256": snapshot_hashes(source)}
            output = Path(tmp) / "trial"
            with self.assertRaisesRegex(ValueError, "replay_run_id"):
                execute(spec, source, samples, output, load_targets())
            self.assertFalse(output.exists())

    def test_rejects_conflicting_snapshot_id_and_noninteger_export_versions_before_fit(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "source"
            samples = fixture(data)
            metadata = read_json(data / "snapshot.json")
            config = read_json(DEFAULT_CONFIG)
            spec = {"request": {**request("conversion_model"), "cutoff_utc": config["validation_period_utc"][1],
                                "previous_cutoff_utc": None, "delta_versions": {"behavior_clean": 0}},
                    "quality_audit": {**quality(), "delta_versions": {"behavior_clean": 0}},
                    "evaluation_period_utc": config["development_evaluation_period_utc"],
                    "training": {**config, "training_bps": {"logistic": 200}, "validation_bps": 200}}
            output = Path(tmp) / "trial"
            for change in ({"snapshot_id": "other"}, {"delta_versions": {"behavior_clean": False}}):
                with self.subTest(change=change):
                    write_json(data / "snapshot.json", {**metadata, **change})
                    with self.assertRaisesRegex(ValueError, "snapshot|Delta"):
                        execute({**spec, "export_sha256": snapshot_hashes(data)}, data, samples, output, load_targets())
                    self.assertFalse(output.exists())

    def test_fit_reload_compare_and_defer_without_publishing(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "source"
            manifest = fixture(data)
            # Dev's October fixture supplies one held-out session. Add 11 independent sessions over 3 days.
            for table in ("observations", "visits", "truth"):
                path = data / (table + ".jsonl")
                template = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
                with path.open("a", encoding="utf-8") as f:
                    for i in range(1, 12):
                        item = json.loads(json.dumps(template))
                        item["session_id"] = "additional-" + str(i)
                        if "prediction_id" in item:
                            item["prediction_id"] = "new-prediction-" + str(i)
                        if "event_id" in item:
                            item["event_id"] = "new-event-" + str(i)
                        for record in [item, *item.get("actions", [])]:
                            for key, value in list(record.items()):
                                if key.endswith("_utc") and value:
                                    record[key] = (datetime.fromisoformat(value) + timedelta(
                                        days=i % 3, minutes=i)).isoformat()
                        f.write(json.dumps(item) + "\n")
            training = {"training_period_utc": ["2019-10-01T00:00:00Z", "2019-10-21T00:00:00Z"],
                        "validation_period_utc": ["2019-10-21T00:00:00Z", "2019-10-27T00:00:00Z"],
                        "training_bps": {"logistic": 200}, "validation_bps": 200}
            base = root / "baseline"
            train_october(DEFAULT_CONFIG, manifest, data, base)
            write_json(base / "cart.json", {"cart_rates_without_with": [0.01, 0.9]})
            baseline = {"current": {"model": str(base / "logistic.json")},
                        "lightgbm": {"model": str(base / "lightgbm.txt"),
                                     "preprocessor": str(base / "preprocessor.json")},
                        "cart": {"rates": str(base / "cart.json")}}
            spec = {"request": {**request("conversion_model"), "sample_version": "synthetic-october-v1",
                                "cutoff_utc": "2019-10-27T00:00:00Z", "previous_cutoff_utc": None},
                    "quality_audit": quality(), "export_sha256": snapshot_hashes(data),
                    "baseline_models": baseline, "training": training,
                    "baseline_sha256": {k: {role: digest(Path(f)) for role, f in entry.items()}
                                        for k, entry in baseline.items()},
                    "evaluation_period_utc": ["2019-10-27T00:00:00Z", "2019-10-30T00:00:00Z"]}
            output = root / "trial"
            source = root / "spec.json"
            write_json(source, spec)
            completed = subprocess.run(
                [sys.executable, "-B", "-m", "ml.retraining.conversion_trial", "--spec", str(source),
                 "--snapshot", str(data), "--samples", str(manifest), "--output", str(output)],
                cwd=Path(__file__).resolve().parents[3], check=False, capture_output=True, text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            result = json.loads(completed.stdout)
            self.assertEqual(result["decision"], "defer")
            self.assertFalse(result["published"])
            self.assertEqual(result, read_json(output / "decision.json"))
            self.assertEqual(result["candidate_sha256"], digest(output / "candidate" / "logistic.json"))
            evaluation = read_json(output / "evaluation" / "report.json")
            self.assertEqual(evaluation["counts"]["common_rows"], 12)
            self.assertEqual(set(evaluation["evaluation"]["all"]["models"]), {"candidate", "current", "lightgbm", "cart"})
            self.assertEqual(evaluation["decision"]["evaluation_days_with_data"], 3)
            training_evidence = read_json(output / "candidate" / "report.json")
            self.assertEqual(training_evidence["models"]["logistic"]["selected_c"], .1)
            self.assertTrue(training_evidence["models"]["logistic"]["validation_predictions"]["reload_exact"])
            with self.assertRaises(FileExistsError):
                execute(spec, data, manifest, output, load_targets())
            with self.assertRaisesRegex(ValueError, "export"):
                execute({**spec, "export_sha256": {}}, data, manifest, root / "bad", load_targets())
            with self.assertRaisesRegex(ValueError, "reserved December"):
                execute({**spec, "evaluation_period_utc": ["2019-12-01T00:00:00Z", "2019-12-04T00:00:00Z"]},
                        data, manifest, root / "bad", load_targets())
            self.assertFalse((root / "bad").exists())
