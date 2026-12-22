"""Immutable worker evidence and recommendation registration input boundaries."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from ml.retraining.recommendation_worker import RecommendationWorker, pin, registration_evidence
from ml.retraining.steps import load_targets, utc
from ml.tests.cli_workspace import cli_workspace


class FrozenWorkerEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "request.json"

    def test_equal_retry_preserves_bytes_and_conflicting_retry_stops(self):
        value = {"run_id": "fixture", "inputs": [1, "한글"]}
        self.assertEqual(pin(self.path, value), value)
        original = self.path.read_bytes()
        self.assertEqual(pin(self.path, {"inputs": [1, "한글"], "run_id": "fixture"}), value)
        self.assertEqual(self.path.read_bytes(), original)
        for changed in ({**value, "run_id": "other"}, {**value, "inputs": [True, "한글"]}):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "Frozen.*changed"):
                pin(self.path, changed)
        self.assertEqual(self.path.read_bytes(), original)

    def test_process_exit_during_write_does_not_publish_partial_json(self):
        script = """
import os, sys
from unittest.mock import patch
from ml.retraining.recommendation_worker import pin
def interrupted(value, stream, **kwargs):
    stream.write('{"partial":')
    stream.flush()
    os.fsync(stream.fileno())
    os._exit(23)
with patch('ml.retraining.recommendation_worker.json.dump', side_effect=interrupted):
    pin(sys.argv[1], {'complete': True})
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.path)],
                                capture_output=True, text=True, timeout=30, **cli_workspace(self.root))
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertFalse(self.path.exists())
        self.assertEqual(pin(self.path, {"complete": True}), {"complete": True})
        self.assertEqual(json.loads(self.path.read_bytes()), {"complete": True})

    def test_failure_before_publication_is_retryable(self):
        with patch("ml.retraining.recommendation_worker.os.link", side_effect=OSError("interrupted")), \
                self.assertRaisesRegex(OSError, "interrupted"):
            pin(self.path, {"complete": True})
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(pin(self.path, {"complete": True}), {"complete": True})

    def test_failure_after_publication_leaves_complete_retryable_evidence(self):
        link = os.link
        def interrupted(source, destination):
            link(source, destination)
            raise OSError("response lost")
        with patch("ml.retraining.recommendation_worker.os.link", side_effect=interrupted), \
                self.assertRaisesRegex(OSError, "response lost"):
            pin(self.path, {"complete": True})
        self.assertEqual(json.loads(self.path.read_bytes()), {"complete": True})
        self.assertEqual(pin(self.path, {"complete": True}), {"complete": True})

    def concurrent_pins(self, values):
        barrier, link = threading.Barrier(len(values)), os.link
        def synchronized(source, destination):
            barrier.wait(timeout=10)
            link(source, destination)
        def attempt(value):
            try:
                return pin(self.path, value)
            except ValueError as error:
                return error
        with patch("ml.retraining.recommendation_worker.os.link", side_effect=synchronized), \
                ThreadPoolExecutor(max_workers=len(values)) as pool:
            return list(pool.map(attempt, values))

    def test_concurrent_equal_writers_publish_one_complete_value(self):
        value = {"inputs": list(range(1000))}
        self.assertEqual(self.concurrent_pins([value] * 4), [value] * 4)
        self.assertEqual(json.loads(self.path.read_bytes()), value)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_concurrent_conflicting_writers_cannot_overwrite_the_winner(self):
        results = self.concurrent_pins([{"input": "first"}, {"input": "second"}])
        winners = [value for value in results if isinstance(value, dict)]
        conflicts = [value for value in results if isinstance(value, ValueError)]
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(conflicts), 1)
        self.assertIn("Frozen worker evidence changed", str(conflicts[0]))
        self.assertEqual(json.loads(self.path.read_bytes()), winners[0])

    def test_legacy_partial_evidence_is_reported_and_preserved(self):
        self.path.write_bytes(b'{"partial":')
        with self.assertRaisesRegex(ValueError, "Frozen.*invalid"):
            pin(self.path, {"complete": True})
        self.assertEqual(self.path.read_bytes(), b'{"partial":')


class RegistrationTimingEvidenceTests(unittest.TestCase):
    def test_distinct_actual_ranker_validation_and_relation_times_remain_visible(self):
        # Reuse the actual frozen-file adapter, CF export and tiny ranker. Only
        # external DB readiness and the promotion gate are replaced for this test.
        from ml.retraining.tests.test_recommendation_inputs import FrozenInputTests
        from ml.rec_model.relation_provenance import read_generation_report, relation_times
        fixture = FrozenInputTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        context = {**fixture.context, "targets": load_targets()}
        worker = RecommendationWorker(fixture.inputs, fixture.output, repeats=20)

        def ready(connection, export):
            manifest = json.loads((export / "manifest.json").read_bytes())
            generation = read_generation_report(export)
            cutoff, last = relation_times(manifest, generation)
            return {"state": "ready", "retriever_version": manifest["retriever_version"],
                    "relation_rows": generation["support"]["relations"],
                    "relation_csv_sha256": manifest["checksums"]["item_neighbors.csv"],
                    "source_json_sha256": manifest["checksums"]["neighbors.json"],
                    "json_batch_matches": True, "data_cutoff_at": cutoff.isoformat(),
                    "train_cutoff_at": last.isoformat()}

        selected = worker.training_input(context)
        with patch.dict(os.environ, {"REC_POSTGRES_DSN": "not-a-real-connection"}), \
                patch("psycopg.connect"), \
                patch("ml.rec_model.load_postgres_relations.load_relations", side_effect=ready):
            retriever = worker.build_relations(context, selected)
        candidate = worker.train(context, selected, retriever)
        root = worker.directory(context)
        training_path = root / "candidate/training.json"
        relation_path = root / "relation.json"
        before = (training_path.read_bytes(), relation_path.read_bytes())
        training, relation = [json.loads(value) for value in before]
        training_end = utc(training["train_cutoff_time_utc"])
        validation_end = utc(training["input_timing"]["validation"][
            "last_raw_session_event_for_rankable_groups_utc"])
        relation_end = utc(relation["train_cutoff_at"])
        self.assertEqual(training_end, utc(selected["last_training_event_utc"]))
        self.assertEqual(validation_end, utc(fixture.requests[51]["last_raw_session_event_utc"]))
        self.assertEqual(relation_end, validation_end)
        self.assertLess(training_end, relation_end)
        self.assertLess(relation_end, utc(context["cutoff_utc"]))
        self.assertGreater(utc(fixture.requests[-1]["last_raw_session_event_utc"]), relation_end)
        with patch("ml.retraining.recommendation_worker.recommendation_decision", return_value="candidate"):
            bundle, receipt, actual_relation = worker.registration_inputs(context, candidate)
            self.assertEqual(worker.registration_inputs(context, candidate), (bundle, receipt, actual_relation))
        self.assertEqual(utc(receipt["train_cutoff_at"]), relation_end)
        self.assertEqual((training_path.read_bytes(), relation_path.read_bytes()), before)
        evidence_path = root / "registration-inputs.json"
        original_evidence = evidence_path.read_bytes()
        evidence = json.loads(original_evidence)
        self.assertFalse(evidence["independent_evaluation_included"])
        self.assertEqual(evidence["ranker_input_timing"], training["input_timing"])
        self.assertEqual(evidence["binding"]["snapshot_id"], context["snapshot_id"])
        self.assertEqual(evidence["sample_user_list_sha256"], selected["sample_user_list_sha256"])
        self.assertEqual(json.loads((bundle / "price-model.json").read_bytes())["training_input"][
            "registration_evidence"], evidence)

        # Even if the latest timestamp remains unchanged, a different frozen
        # snapshot/sample/table set, relation source or component must be rejected.
        identity = evidence["training_candidate_id"]
        for key, changed in (("snapshot_id", "other"), ("sample_version", "other"),
                             ("delta_versions", {"silver_behavior": 42}),
                             ("cutoff_utc", "2019-11-16T00:00:00Z"),
                             ("sample_user_list_sha256", "f" * 64),
                             ("selection_sha256", "f" * 64),
                             ("retriever_version", "other")):
            with self.subTest(component=key), self.assertRaises(ValueError):
                registration_evidence(root, context, identity, {**training, key: changed}, relation)
        source_path = root / "relation-source.json"
        original_source = source_path.read_bytes()
        source = json.loads(original_source)
        for field, changed in (("data_version", "f" * 64), ("retriever_version", "other")):
            invalid = deepcopy(source)
            invalid["manifest"][field] = changed
            source_path.write_text(json.dumps(invalid), encoding="utf-8")
            with self.subTest(relation_source=field), self.assertRaises(ValueError):
                registration_evidence(root, context, identity, training, relation)
            source_path.write_bytes(original_source)
        with self.assertRaisesRegex(ValueError, "Relation registration evidence differs"):
            registration_evidence(root, context, identity, training,
                                  {**relation, "train_cutoff_at": context["cutoff_utc"]})
        invalid = deepcopy(training)
        invalid["input_timing"]["validation"]["last_raw_session_event_for_rankable_groups_utc"] = context["cutoff_utc"]
        with self.assertRaisesRegex(ValueError, "fitted window"):
            registration_evidence(root, context, identity, invalid, relation)
        self.assertEqual(evidence_path.read_bytes(), original_evidence)


if __name__ == "__main__":
    unittest.main()
