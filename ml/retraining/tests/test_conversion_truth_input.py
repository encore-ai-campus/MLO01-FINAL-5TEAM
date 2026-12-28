import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta
from tempfile import gettempdir
from unittest.mock import patch

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:
    pa = None

from ml.conversion_model.data_prep.import_prediction_truth import import_truth
from ml.conversion_model.storage import read_json, staging_directory, write_json
from ml.conversion_model.tests.test_october_training import fixture
from ml.retraining.conversion_trial import execute, snapshot_hashes
from ml.retraining.steps import load_targets
from ml.retraining.tests.test_steps import quality, request
from ml.tests.cli_workspace import cli_workspace


@unittest.skipUnless(pa, "Team truth preflight runs in the Parquet worker")
class ConversionTruthInputTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(staging_directory(gettempdir()))
        self.folder, self.labels, self.times = root / "snapshot", root / "labels.parquet", root / "times.jsonl"
        self.samples = fixture(self.folder)
        self.replay = "october-synthetic"
        self.spec = {"request": {**request("conversion_model"), "replay_run_id": self.replay,
                                 "sample_version": "synthetic-october-v1",
                                 "cutoff_utc": "2019-10-27T00:00:00Z", "previous_cutoff_utc": None},
                     "quality_audit": quality(), "evaluation_period_utc": ["2019-10-27T00:00:00Z", "2019-11-01T00:00:00Z"],
                     "training": {"training_bps": {"logistic": 200}, "validation_bps": 200,
                                  "training_period_utc": ["2019-10-01T00:00:00Z", "2019-10-21T00:00:00Z"],
                                  "validation_period_utc": ["2019-10-21T00:00:00Z", "2019-10-27T00:00:00Z"]}}
        self.metadata = self.folder / "snapshot.json"
        write_json(self.metadata, {**read_json(self.metadata), "snapshot_id": self.spec["request"]["snapshot_id"],
                                   "delta_versions": self.spec["request"]["delta_versions"]})
        self.truth = self.folder / "truth.jsonl"
        self.times.write_text(''.join(json.dumps({**row, 'fixture_only': False,
            'snapshot_id': self.spec['request']['snapshot_id']}) + '\n' for row in self.read_lines('truth')),
            encoding='utf-8')
        visits = {row["session_id"]: row for row in self.read_lines("visits")}
        self.parquet_rows = []
        for truth in self.read_lines("truth"):
            session = truth["session_id"]
            self.parquet_rows.append({**{key: truth[key] for key in ("source", "replay_run_id", "user_id", "prediction_id", "label")},
                                      "visit_id": session, "visit_closed_at": visits[session]["ended_at_utc"],
                                      "status": "final", "reason": None, "fixture_only": False,
                                      "snapshot_id": self.spec["request"]["snapshot_id"]})
        another = {**self.read_lines("observations")[0], "replay_run_id": "another-run", "prediction_id": "other-p"}
        with (self.folder / "observations.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(another) + "\n")
        self.parquet_rows.append({**self.parquet_rows[0], "replay_run_id": "another-run", "prediction_id": "other-p"})
        pq.write_table(pa.Table.from_pylist(self.parquet_rows), self.labels)
        self.freeze(self.times)

    def read_lines(self, name):
        return [json.loads(line) for line in (self.folder / (name + ".jsonl")).read_text(encoding="utf-8").splitlines()]

    def freeze(self, confirmations):
        self.truth.unlink()
        result = import_truth(self.labels, self.replay, self.truth, confirmations)
        self.spec["export_sha256"] = snapshot_hashes(self.folder)
        return result

    def check(self, *, confirmations=True, visit_close_basis="deadline", check_only=True):
        with patch("ml.retraining.conversion_trial.fit_logistic", side_effect=AssertionError("Unexpected training")):
            return execute(self.spec, self.folder, self.samples, self.folder.parent / "output", load_targets(),
                           team_labels=self.labels, confirmations=self.times if confirmations else None,
                           check_only=check_only, visit_close_basis=visit_close_basis)

    def test_imported_truth_is_pinned_to_replay_and_cutoffs_before_training(self):
        result = self.check()
        proof = result["training_input"]["prediction_truth_import"]
        self.assertEqual(proof["replay_run_id"], self.replay)
        self.assertEqual(result["training_input"]["replay_run_id"], self.replay)
        self.assertEqual(proof["verified_final_visit_closes"], len(self.parquet_rows) - 1)
        self.assertEqual(proof["truth_sha256"], self.spec["export_sha256"]["truth.jsonl"])
        self.assertEqual(result["usable_rows"], {"training": 321, "validation": 64, "evaluation": 1})
        self.assertNotIn("source_or_run_mismatch", result["label_status_counts"]["training"])
        self.assertFalse(result["trained"] or result["published"])

    def test_changed_close_fails_preflight_and_fitting_even_when_frozen_truth_is_identical(self):
        row = self.parquet_rows[0]
        row["visit_closed_at"] = (datetime.fromisoformat(row["visit_closed_at"]) - timedelta(minutes=5)).isoformat()
        pq.write_table(pa.Table.from_pylist(self.parquet_rows), self.labels)
        converted = import_truth(self.labels, self.replay, self.folder.parent / "new-truth.jsonl", self.times)
        self.assertEqual(converted["truth_sha256"], self.spec["export_sha256"]["truth.jsonl"])
        for check_only in (True, False):
            with self.subTest(check_only=check_only), self.assertRaisesRegex(ValueError, "frozen visit for p-0"):
                self.check(check_only=check_only)

    def test_team_first_closed_second_and_label_availability_have_distinct_meanings(self):
        for row in self.parquet_rows:
            row["visit_closed_at"] = (datetime.fromisoformat(row["visit_closed_at"]) + timedelta(seconds=1)).isoformat()
        pq.write_table(pa.Table.from_pylist(self.parquet_rows), self.labels)
        result = self.check(visit_close_basis="first_closed_second")
        self.assertEqual(result["usable_rows"], {"training": 321, "validation": 64, "evaluation": 1})
        with self.assertRaisesRegex(ValueError, "frozen visit"):
            self.check(visit_close_basis="deadline")
        times = [json.loads(line) for line in self.times.read_text(encoding="utf-8").splitlines()]
        closed = datetime.fromisoformat(self.parquet_rows[0]["visit_closed_at"])
        # A separate confirmation may arrive in the first closed second, including at its start.
        self.assertEqual(datetime.fromisoformat(times[0]["confirmed_at_utc"]), closed)
        times[0]["confirmed_at_utc"] = (closed - timedelta(microseconds=1)).isoformat()
        self.times.write_text("".join(json.dumps(row) + "\n" for row in times), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Confirmation must follow"):
            self.check(visit_close_basis="first_closed_second")

    def test_check_only_cli_does_not_require_baseline_models_or_an_output_directory(self):
        spec_path = self.folder.parent / "run.json"
        write_json(spec_path, self.spec)
        completed = subprocess.run(
            [sys.executable, "-B", "-m", "ml.retraining.conversion_trial", "--spec", str(spec_path),
             "--snapshot", str(self.folder), "--samples", str(self.samples), "--team-labels", str(self.labels),
             "--confirmations", str(self.times), "--check-inputs"],
            capture_output=True, text=True, **cli_workspace(spec_path.parent))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout), self.check())

    def test_changed_confirmation_or_wrong_replay_cannot_use_the_frozen_export(self):
        with self.assertRaisesRegex(ValueError, "frozen truth"):
            self.check(confirmations=False)
        self.spec["request"]["replay_run_id"] = "another-run"
        with self.assertRaisesRegex(ValueError, "frozen visit"):
            self.check()
        del self.spec["request"]["replay_run_id"]
        with self.assertRaisesRegex(ValueError, "supplied together"):
            self.check()

    def test_missing_confirmation_does_not_become_a_training_label(self):
        self.assertGreater(self.freeze(None)["states"]["pending"], 0)
        with self.assertRaisesRegex(ValueError, "Both labels required"):
            self.check(confirmations=False)

    def test_snapshot_must_identify_actual_delta_versions(self):
        metadata = read_json(self.metadata)
        del metadata["delta_versions"]
        write_json(self.metadata, metadata)
        self.spec["export_sha256"] = snapshot_hashes(self.folder)
        with self.assertRaisesRegex(ValueError, "pinned Delta"):
            self.check()

    def test_test_only_wrong_or_missing_label_snapshot_stops_before_fit(self):
        for change in ({'fixture_only': True}, {'fixture_only': None}, {'fixture_only': 0},
                       {'snapshot_id': 'another-snapshot'}, {'snapshot_id': None}):
            rows = [dict(row, **change) for row in self.parquet_rows]
            pq.write_table(pa.Table.from_pylist(rows), self.labels)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'fixture_only|snapshot_id'):
                self.check()
        for missing in ('snapshot_id', 'fixture_only'):
            rows = [{k:v for k,v in row.items() if k != missing} for row in self.parquet_rows]
            pq.write_table(pa.Table.from_pylist(rows), self.labels)
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, 'require snapshot_id'):
                self.check()

    def test_check_only_never_fits_scores_registers_or_connects(self):
        with patch('sklearn.linear_model.LogisticRegression.fit', side_effect=AssertionError('Real fit prohibited')) as fit, \
                patch('lightgbm.train', side_effect=AssertionError('Real tree fit prohibited')) as tree, \
                patch('ml.retraining.conversion_trial.compare', side_effect=AssertionError('Scoring prohibited')) as score, \
                patch('ml.trial_registry.register_trial', side_effect=AssertionError('Registration prohibited')) as registry, \
                patch('socket.socket.connect', side_effect=AssertionError('Network prohibited')) as network:
            result = self.check()
        self.assertFalse(result['trained'] or result['published'])
        for forbidden in (fit, tree, score, registry, network):
            forbidden.assert_not_called()

    def test_invalid_confirmation_scope_stops_before_fitting(self):
        original = self.times.read_bytes()
        rows = [json.loads(line) for line in original.splitlines()]
        for field, value in (('fixture_only', True), ('fixture_only', 0),
                             ('snapshot_id', 'another-snapshot'), ('snapshot_id', None)):
            changed = [dict(row) for row in rows]
            changed[-1][field] = value
            self.times.write_text(''.join(json.dumps(row) + '\n' for row in changed), encoding='utf-8')
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, 'fixture_only|snapshot_id'):
                self.check()
        self.times.write_bytes(original)
        self.assertEqual(self.check()['usable_rows']['training'], 321)

    def test_partial_action_seq_is_counted_and_valid_rows_continue(self):
        from copy import deepcopy
        baseline = self.check()
        observations = self.read_lines('observations')
        cases = [('training', next(row for row in observations if row['prediction_id'] == 'p-1'))]
        cases += [(split, next(row for row in observations if row['event_time_utc'].startswith(day)))
                  for split, day in [('validation', '2019-10-21'), ('evaluation', '2019-10-27')]]
        for split, source in cases:
            original = deepcopy(source['actions'])
            for missing in (0, 1):
                source['actions'] = deepcopy(original)
                for seq, action in enumerate(source['actions'], 1):
                    action.update(seq=seq, event_id=source['event_id'] if seq == 2 else 'previous-action')
                del source['actions'][missing]['seq']
                (self.folder/'observations.jsonl').write_text(''.join(json.dumps(row) + '\n'
                    for row in observations), encoding='utf-8')
                self.spec['export_sha256'] = snapshot_hashes(self.folder)
                with self.subTest(split=split, missing_action=missing):
                    result = self.check()
                    self.assertEqual(result['usable_rows'], {**baseline['usable_rows'],
                                                            split: baseline['usable_rows'][split] - 1})
                    self.assertEqual(result['training_input']['model_input_issues'][split]['logistic:invalid_actions'], 1)
                    self.assertEqual(result['label_status_counts'], baseline['label_status_counts'])
                    self.assertFalse(result['trained'] or result['published'])
            source['actions'] = original
        (self.folder/'observations.jsonl').write_text(''.join(json.dumps(row) + '\n'
            for row in observations), encoding='utf-8')
        self.spec['export_sha256'] = snapshot_hashes(self.folder)
        self.assertEqual(self.check()['usable_rows'], baseline['usable_rows'])


class SnapshotEvaluationOrderTest(unittest.TestCase):
    def test_validated_session_order_reaches_first_prediction_and_coupon_selection(self):
        from ml.conversion_model.data_prep.team_data import TeamSnapshot, load_samples
        from ml.conversion_model.evaluation.session_order import ordered_predictions
        from ml.conversion_model.evaluation.coupon import first_coupon_indices
        from ml.conversion_model.models.logistic.features import utc_datetime
        import copy
        root = self.enterContext(staging_directory(gettempdir()))
        folder = root / 'synthetic'
        sample = load_samples(fixture(folder))[200]
        source = TeamSnapshot.load(folder)
        first = source.observations['p-1']
        later = copy.deepcopy(first)
        later.update(prediction_id='p-tie', event_id='e-tie')
        later['actions'] = [first['actions'][-1], {**first['actions'][-1], 'seq': 3, 'event_id': 'e-tie'}]
        source.observations['p-tie'] = later
        source.truth['p-tie'] = {**source.truth['p-1'], 'prediction_id': 'p-tie'}
        rows, _ = source.rows(sample, utc_datetime('2019-10-01T00:00:00Z'), utc_datetime('2019-10-21T00:00:00Z'))
        rows = [r for r in rows if r['event_id'] in {'p-1', 'p-tie'}]
        self.assertEqual([r['seq'] for r in rows], [2, 3])
        for items in (rows, rows[::-1]):
            order = ordered_predictions(items, session_field='visit_id', source_field='source_record')
            self.assertEqual(items[order[0]]['event_id'], 'p-1')
            scores = [0.11 if r['event_id'] == 'p-1' else 0.29 for r in items]
            selected = first_coupon_indices(items, scores, order, session_field='visit_id', lower=0.1, upper=0.3)
            self.assertEqual([items[i]['event_id'] for i in selected], ['p-1'])
        del rows[0]['seq']
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            ordered_predictions(rows, session_field='visit_id', source_field='source_record')
