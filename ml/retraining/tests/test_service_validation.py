"""Read-only candidate/service contracts; no network, training, DB or registry writes."""

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from ml.conversion_model.storage import digest, read_json, write_json
from ml.retraining.service_validation import (
    CheckedRecommendationInputs, ServiceValidation, create_conversion_validation,
)


class ServiceValidationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.context = {"run_id": "candidate-test", "model": "conversion_model", "current_version": "current"}
        self.runtime_path = self.root / "runtime.json"
        self.inputs_path = self.root / "inputs.json"
        write_json(self.runtime_path, {"run_id": "candidate-test", "model": "conversion_model",
            "current_version": "current", "source": "deployed-input-probe", "status": "pass",
            "live_feature_version": "sequence-input-v1", "checked_at_utc": "2026-01-01T00:00:00Z"})
        self.features = {"sequence_actions": 2, "same_product_view_run": 2, "product_switch_rate": 0,
                         "returned_to_product": 0, "last_pair": "view_view_same", "product_pattern": "AA"}
        write_json(self.inputs_path, {"run_id": "candidate-test", "model": "conversion_model",
            "feature_version": "sequence-input-v1", "rows": [{"request_id": "actual-event-anchor", "inputs": self.features}]})
        self.current = {"conversion_model_version": "current", "bundle_sha256": "a" * 64,
                        "settings": {"input_version": "sequence-input-v1"}}
        self.pointer = {"conversion_model_version": "candidate", "bundle_key": "immutable/candidate/purchase.json",
            "bundle_sha256": "b" * 64, "mlflow_model": "rec_conversion", "mlflow_version": "2",
            "settings": {"input_version": "sequence-input-v1"}}
        self.publisher = Mock()
        self.publisher.current.return_value = self.current
        self.publisher.verified_candidate.return_value = self.pointer
        self.metadata = {"conversion_model_version": "current", "bundle_sha256": "a" * 64}
        self.native = Mock()
        self.native.predict.return_value = {"purchase_probability": .13299370166339736}
        self.refresh()

    def refresh(self):
        self.settings = {"online_evidence": {"path": str(self.runtime_path), "sha256": digest(self.runtime_path)},
            "probe_inputs": {"path": str(self.inputs_path), "sha256": digest(self.inputs_path)},
            "model_info_url": "http://unused.invalid/model"}
        self.checker = ServiceValidation(self.settings, publisher=self.publisher,
            metadata=lambda: self.metadata, loader=lambda pointer: self.native)

    def check(self, registration=None):
        with redirect_stdout(io.StringIO()) as output:
            result = self.checker.serving_validation_passed(self.context, "candidate", registration or self.pointer)
        self.assertIn("ML_SERVICE_CHECK", output.getvalue())
        return result

    def test_candidate_scores_and_versions_checked_without_publication(self):
        self.assertTrue(self.check())
        self.publisher.check_bundle.assert_called_once_with(self.pointer)
        self.publisher.verified_candidate.assert_called_once_with("candidate-test")
        self.native.predict.assert_called_once_with(self.features)
        self.assertEqual(self.checker.last_result["probe"]["requests"], 1)
        self.assertEqual(self.checker.last_result["status"], "pass")
        self.publisher.change.assert_not_called()
        self.publisher.sync_alias.assert_not_called()
        self.publisher.release_owned_candidate.assert_not_called()

    def test_different_feature_definition_defers_before_loading(self):
        self.pointer["settings"]["input_version"] = "different"
        self.assertFalse(self.check())
        self.publisher.check_bundle.assert_not_called()
        self.native.predict.assert_not_called()

    def test_missing_runtime_does_not_copy_candidate_feature_tag(self):
        self.runtime_path.unlink()
        self.assertFalse(self.check())
        self.publisher.verified_candidate.assert_not_called()
        self.assertNotIn("live_feature_version", self.checker.last_result)

    def test_wrong_run_or_model_or_derived_version_is_not_runtime_evidence(self):
        for change in ({"run_id": "another"}, {"model": "rec_model"},
                       {"source": "candidate-tag-copy"}, {"checked_at_utc": "2999-01-01T00:00:00Z"}):
            original = read_json(self.runtime_path)
            write_json(self.runtime_path, {**original, **change})
            self.refresh()
            with self.subTest(change=change):
                self.assertFalse(self.check())
            write_json(self.runtime_path, original)

    def test_modified_probe_file_fails_checksum(self):
        self.inputs_path.write_bytes(self.inputs_path.read_bytes() + b"\n")
        self.assertFalse(self.check())
        self.native.predict.assert_not_called()

    def test_wrong_candidate_registration_or_unavailable_bundle_is_not_success(self):
        wrong = {**self.pointer, "bundle_sha256": "c" * 64}
        self.assertFalse(self.check(wrong))
        self.publisher.check_bundle.side_effect = ValueError("Bad immutable candidate")
        self.assertFalse(self.check())

    def test_api_current_model_and_bundle_must_match_pointer(self):
        for change in ({"conversion_model_version": "other"}, {"bundle_sha256": "other"}):
            original = self.metadata
            self.metadata = {**original, **change}
            with self.subTest(change=change):
                self.assertFalse(self.check())
            self.metadata = original

    def test_unreadable_current_pointer_propagates_on_both_reads(self):
        for first in (True, False):
            for error in (json.JSONDecodeError("invalid pointer", "{", 1),
                          UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid pointer")):
                with self.subTest(first=first, error=type(error).__name__):
                    self.publisher.current.side_effect = [error] if first else [self.current, error]
                    with self.assertRaises(RuntimeError) as raised:
                        self.check()
                    self.assertIs(raised.exception.__cause__, error)
                    self.publisher.release_owned_candidate.assert_not_called()

    def test_current_version_change_during_verification_defers(self):
        self.publisher.current.side_effect = [self.current, {**self.current, "conversion_model_version": "changed"}]
        self.assertFalse(self.check())

    def test_matching_missing_or_invalid_current_checksums_cannot_pass(self):
        for value in (None, "", "bad", "g" * 64):
            self.current["bundle_sha256"] = value
            self.metadata["bundle_sha256"] = value
            with self.subTest(value=value):
                self.assertFalse(self.check())
        self.publisher.verified_candidate.assert_not_called()
        self.native.predict.assert_not_called()

    def test_invalid_probability_or_probe_input_count_cannot_pass(self):
        for value in (float("nan"), float("inf"), -0.1, 1.1):
            self.native.predict.return_value = {"purchase_probability": value}
            with self.subTest(value=value):
                self.assertFalse(self.check())
        self.native.predict.return_value = {"purchase_probability": .2}
        inputs = read_json(self.inputs_path)
        write_json(self.inputs_path, {**inputs, "rows": []})
        self.refresh()
        self.assertFalse(self.check())

    def test_recommendation_18_inputs_and_relation_pointer_checked(self):
        from reco.core import FEATURES
        self.context["model"] = "rec_model"
        runtime = read_json(self.runtime_path)
        write_json(self.runtime_path, {**runtime, "model": "rec_model", "live_feature_version": "input-code"})
        write_json(self.inputs_path, {"run_id": self.context["run_id"], "model": "rec_model",
            "feature_version": "input-code", "features": FEATURES,
            "rows": [{"request_id": "real-anchor", "candidate_id": "1", "inputs": [0.] * 18}]})
        self.current = {"rec_model_version": "current", "bundle_sha256": "a" * 64,
                        "settings": {"feature_schema_version": "input-code"}}
        self.pointer = {"rec_model_version": "candidate", "bundle_key": "immutable/candidate/manifest.json",
            "bundle_sha256": "b" * 64, "mlflow_model": "rec_recommendation", "mlflow_version": "2",
            "settings": {"feature_schema_version": "input-code", "retriever_version": "ready-relation"}}
        self.publisher.current.return_value = self.current
        self.publisher.verified_candidate.return_value = self.pointer
        self.metadata = {"rec_model_version": "current", "bundle_sha256": "a" * 64}
        self.native.predict.return_value = [.42]
        self.refresh()
        registration = {**self.pointer, "retriever_version": "ready-relation"}
        self.assertTrue(self.check(registration))
        self.assertFalse(self.check({**registration, "retriever_version": "another-relation"}))
        self.publisher.check_bundle.assert_called_with(self.pointer)
        self.assertEqual(self.native.predict.call_args.args[0].shape, (1, 18))
        wrong = read_json(self.inputs_path)
        wrong["features"] = list(reversed(FEATURES))
        write_json(self.inputs_path, wrong)
        self.refresh()
        self.assertFalse(self.check(registration))

    def test_recommendation_candidates_keep_request_identity_and_allow_missing_price(self):
        from reco.core import FEATURES
        self.context["model"] = "rec_model"
        runtime = read_json(self.runtime_path)
        write_json(self.runtime_path, {**runtime, "model": "rec_model"})
        vector = [0.] * 18
        vector[FEATURES.index("price_missing")] = 1.
        record = {"run_id": self.context["run_id"], "model": "rec_model",
                  "feature_version": "sequence-input-v1", "features": FEATURES,
                  "rows": [{"request_id": "same-request", "candidate_id": product, "inputs": vector}
                           for product in ("1", "2")]}
        write_json(self.inputs_path, record)
        self.refresh()
        self.native.predict.return_value = [.1, .2]
        result = self.checker.probe(self.context, self.native)
        self.assertEqual((result["requests"], result["scored_rows"]), (1, 2))
        self.assertEqual(self.native.predict.call_args.args[0][0, FEATURES.index("price_distance")], 0)
        self.assertEqual(self.native.predict.call_args.args[0][0, FEATURES.index("price_missing")], 1)
        # Null/NaN and inconsistent flags must be rejected before prediction,
        # including missing prices and observed prices.
        for distance, missing in ((None, 1), (float("nan"), 1), (None, 0), (1., 1),
                                  (-1., 0), (0., .5), (0., 2), (0., None)):
            with self.subTest(distance=distance, missing=missing):
                row = record["rows"][0]["inputs"]
                row[FEATURES.index("price_distance")] = distance
                row[FEATURES.index("price_missing")] = missing
                # Deliberately malformed external JSON cannot be emitted by
                # our strict writer; the reader must still reject it.
                self.inputs_path.write_text(json.dumps(record), encoding="utf-8")
                self.refresh()
                self.native.predict.reset_mock()
                with self.assertRaises(ValueError):
                    self.checker.probe(self.context, self.native)
                self.native.predict.assert_not_called()
        vector[FEATURES.index("price_distance")] = 0.
        vector[FEATURES.index("price_missing")] = 1.
        record["rows"][1]["candidate_id"] = "1"
        write_json(self.inputs_path, record)
        self.refresh()
        with self.assertRaisesRegex(ValueError, "probe candidates"):
            self.checker.probe(self.context, self.native)

    def test_metadata_authentication_reuses_one_existing_source(self):
        from ml.retraining.service_validation import api_metadata
        import os
        response = Mock(status=200)
        response.read.return_value = b'{"conversion_model_version":"current"}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch.dict(os.environ, {"UNIT_TEST_API_TOKEN": "not-a-real-secret"}), \
                patch("ml.retraining.service_validation.build_opener") as opener:
            open_url = opener.return_value.open
            open_url.return_value = response
            value = api_metadata({"model_info_url": "http://unused.invalid", "token_env": "UNIT_TEST_API_TOKEN"})
            self.assertEqual(value["conversion_model_version"], "current")
            self.assertEqual(open_url.call_args.args[0].get_method(), "GET")
        with self.assertRaises(ValueError):
            api_metadata({"model_info_url": "http://unused.invalid", "token_env": "UNIT_TEST_API_TOKEN", "token_file": "unused"})

    def test_metadata_does_not_forward_authentication_on_redirect(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        from urllib.error import HTTPError
        from ml.retraining.service_validation import api_metadata
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/redirect-target")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.dict("os.environ", {"UNIT_TEST_API_TOKEN": "unit-only"}):
                with self.assertRaises(HTTPError):
                    api_metadata({"model_info_url": f"http://127.0.0.1:{server.server_port}/model",
                                  "token_env": "UNIT_TEST_API_TOKEN"})
            self.assertEqual(received, ["/model"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_invalid_metadata_address_or_authentication_is_rejected_before_request(self):
        from ml.retraining.service_validation import api_metadata
        with patch("ml.retraining.service_validation.build_opener") as opener:
            for address in ("file:///model", "http://user:secret@unused.invalid/model",
                            "https://unused.invalid/model?token=secret", "https://unused.invalid/model#fragment"):
                with self.subTest(address=address), self.assertRaises(ValueError):
                    api_metadata({"model_info_url": address})
            for token in ("", "a b", "a\nb", "비밀"):
                with patch.dict("os.environ", {"UNIT_TEST_API_TOKEN": token}), self.assertRaises(ValueError):
                    api_metadata({"model_info_url": "http://unused.invalid", "token_env": "UNIT_TEST_API_TOKEN"})
            opener.assert_not_called()

    def test_conversion_factory_reuses_pinned_run_spec(self):
        import os
        path = self.root / "run.json"
        write_json(path, {"service_validation": self.settings})
        with patch.dict(os.environ, {"ML_CONVERSION_RUN_SPEC": str(path), "ML_CONVERSION_SPEC_SHA256": digest(path)}):
            self.assertIsInstance(create_conversion_validation(), ServiceValidation)
            path.write_bytes(path.read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "spec changed"):
                create_conversion_validation()

    def test_recommendation_wrapper_preserves_original_input_provider(self):
        source = Mock()
        source.spec = {"service_validation": self.settings}
        provider = CheckedRecommendationInputs(source)
        provider.training_input("context")
        source.training_input.assert_called_once_with("context")
        provider.validation = Mock()
        provider.validation.serving_validation_passed.return_value = True
        self.assertTrue(provider.serving_validation_passed(self.context, "candidate", self.pointer))
        source.bound.assert_called_once_with(self.context)
        source.verify_inputs.assert_called_once_with(self.context)


if __name__ == "__main__":
    unittest.main()
