"""Exercise the new DAG authentication boundary without starting Airflow."""
import importlib.util
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError


class ModelVersionAuthenticationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sdk = ModuleType("airflow.sdk")
        sdk.DAG = sdk.get_current_context = sdk.task = object()
        tasks = ModuleType("ml.retraining.airflow_tasks")
        tasks.add_model_tasks = object()
        steps = ModuleType("ml.retraining.steps")
        steps.load_targets = object()
        deps = {"airflow": ModuleType("airflow"), "airflow.sdk": sdk,
                "ml.retraining.airflow_tasks": tasks, "ml.retraining.steps": steps}
        spec = importlib.util.spec_from_file_location("dag_auth_under_test", Path(__file__).with_name("retraining_dag.py"))
        cls.dag = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, deps):
            spec.loader.exec_module(cls.dag)

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.token_file = Path(self.tmp.name, "token")
        self.token_file.write_text("local-test-token\n", encoding="utf-8")
        self.requests = []
        self.replies = []
        self.reply = {"conversion_model_version": "conversion-fixture", "bundle_sha256": "a" * 64}
        self.redirect = False
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.requests.append((self.path, self.headers.get("Authorization")))
                if self.path == "/redirected":
                    self.send_response(500)
                    self.end_headers()
                    return
                if test.redirect:
                    self.send_response(302)
                    self.send_header("Location", "/redirected")
                    self.end_headers()
                    return
                if self.headers.get("Authorization") != "Bearer local-test-token":
                    self.send_response(401)
                    self.end_headers()
                    return
                reply = test.replies.pop(0) if test.replies else test.reply
                body = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        def close_server():
            self.server.shutdown()
            self.thread.join(2)
            self.server.server_close()
        self.addCleanup(close_server)
        env = patch.dict(os.environ, {
            "MODEL_VERSION_API": "http://127.0.0.1:" + str(self.server.server_port),
            "MODEL_VERSION_TOKEN_FILE": str(self.token_file),
        })
        env.start()
        self.addCleanup(env.stop)

    def publisher(self):
        production = SimpleNamespace(
            version=7, tags={"deploy_version": "conversion-fixture", "bundle_sha256": "a" * 64})
        registry = SimpleNamespace(get_model_version_by_alias=lambda *_: production)
        return SimpleNamespace(
            current=lambda: {"conversion_model_version": "conversion-fixture",
                             "bundle_sha256": "a" * 64, "mlflow_version": "7"},
            registry=registry, registered="rec_conversion", version_field="conversion_model_version")

    def test_bearer_reaches_serving_and_all_deployment_identifiers_must_match(self):
        versions = ModuleType("mlops.model_versions")
        versions.configured_publisher = lambda _: self.publisher()
        with patch.dict(sys.modules, {"mlops.model_versions": versions}):
            worker = self.dag.PublishingWorker(object())
            self.assertTrue(worker.serving_version_is_healthy(
                {"model": "conversion_model"}, "conversion-fixture"))
            for changed in (
                {"conversion_model_version": "different"},
                {"bundle_sha256": "b" * 64},
                {"bundle_sha256": None},
            ):
                with self.subTest(changed=changed):
                    self.reply = {"conversion_model_version": "conversion-fixture",
                                  "bundle_sha256": "a" * 64, **changed}
                    self.assertFalse(worker.serving_version_is_healthy(
                        {"model": "conversion_model"}, "conversion-fixture"))
        self.assertEqual(len(self.requests), 4)
        self.assertTrue(all(path == "/internal/model-version/conversion_model"
                            and token == "Bearer local-test-token" for path, token in self.requests))

    def test_missing_or_malformed_secret_sends_no_http_request(self):
        for value in ("", "  ", "token\r\nInjected: value", "nonascii-\u2603"):
            with self.subTest(kind=repr(value)):
                self.token_file.write_text(value, encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.dag._read_serving_version("conversion_model")
        self.assertEqual(self.requests, [])

    def test_wrong_token_is_rejected_and_redirect_is_not_followed(self):
        self.token_file.write_text("wrong-token", encoding="utf-8")
        with self.assertRaises(HTTPError) as error:
            self.dag._read_serving_version("conversion_model")
        self.assertEqual(error.exception.code, 401)
        self.token_file.write_text("local-test-token", encoding="utf-8")
        self.redirect = True
        with self.assertRaises(HTTPError) as error:
            self.dag._read_serving_version("conversion_model")
        self.assertEqual(error.exception.code, 302)
        self.assertEqual([path for path, _ in self.requests],
                         ["/internal/model-version/conversion_model"] * 2)

    def test_invalid_url_or_model_is_rejected_before_credentials_leave(self):
        for url in ("file:///tmp/model", "http://user:pass@127.0.0.1", "http://127.0.0.1?x=1"):
            with self.subTest(url=url), patch.dict(os.environ, {"MODEL_VERSION_API": url}):
                with self.assertRaises(ValueError):
                    self.dag._read_serving_version("conversion_model")
        with self.assertRaises(ValueError):
            self.dag._read_serving_version("../unrelated")
        self.assertEqual(self.requests, [])

    def test_post_publish_waits_for_periodic_api_reload_and_transient_503(self):
        versions = ModuleType("mlops.model_versions")
        versions.configured_publisher = lambda _: self.publisher()
        clock = [100.0]
        def pause(seconds):
            clock[0] += seconds
        old = {"conversion_model_version": "conversion-old", "bundle_sha256": "b" * 64}
        ready = {"conversion_model_version": "conversion-fixture", "bundle_sha256": "a" * 64}
        with patch.dict(sys.modules, {"mlops.model_versions": versions}), \
                patch.object(self.dag, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(self.dag, "sleep", side_effect=pause), \
                patch.object(self.dag, "_read_serving_version", side_effect=[
                    old, HTTPError("http://fixture", 503, "loading", None, None), ready,
                ]) as probe:
            worker = self.dag.PublishingWorker(object())
            self.assertTrue(worker.serving_version_is_healthy(
                {"model": "conversion_model", "current_version": "conversion-old"}, "conversion-fixture"))
        self.assertEqual(probe.call_count, 3)
        self.assertEqual(clock[0], 102.0)
        self.assertTrue(all(call.kwargs["timeout"] <= 5 for call in probe.call_args_list))

    def test_old_api_expires_at_deadline_and_does_not_accept_a_fallback(self):
        versions = ModuleType("mlops.model_versions")
        versions.configured_publisher = lambda _: self.publisher()
        clock = [0.0]
        def pause(seconds):
            clock[0] += seconds
        context = {"model": "conversion_model", "current_version": "conversion-old"}
        old = {"conversion_model_version": "conversion-old", "bundle_sha256": "b" * 64}
        with patch.dict(sys.modules, {"mlops.model_versions": versions}), \
                patch.dict(os.environ, {"MODEL_VERSION_WAIT_SECONDS": "2.5", "MODEL_VERSION_POLL_SECONDS": "1"}), \
                patch.object(self.dag, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(self.dag, "sleep", side_effect=pause), \
                patch.object(self.dag, "_read_serving_version", return_value=old) as probe:
            worker = self.dag.PublishingWorker(object())
            self.assertFalse(worker.serving_version_is_healthy(context, "conversion-fixture"))
            self.assertEqual(probe.call_count, 3)
            self.assertEqual(clock[0], 2.5)
        fallback = {"conversion_model_version": "conversion-fixture", "bundle_sha256": "a" * 64,
                    "is_fallback": True}
        with patch.dict(sys.modules, {"mlops.model_versions": versions}), \
                patch.object(self.dag, "_read_serving_version", return_value=fallback), \
                patch.object(self.dag, "sleep") as pause:
            self.assertFalse(worker.serving_version_is_healthy(context, "conversion-fixture"))
            pause.assert_not_called()

    def test_publication_change_and_wrong_loaded_bundle_fail_without_retry(self):
        versions = ModuleType("mlops.model_versions")
        publisher = self.publisher()
        versions.configured_publisher = lambda _: publisher
        worker = self.dag.PublishingWorker(object())
        context = {"model": "conversion_model", "current_version": "conversion-old"}
        ready = {"conversion_model_version": "conversion-fixture", "bundle_sha256": "a" * 64}
        for changed in ({"bundle_sha256": "b" * 64}, {"conversion_model_version": "unrelated"}):
            with self.subTest(changed=changed), patch.dict(sys.modules, {"mlops.model_versions": versions}), \
                    patch.object(self.dag, "_read_serving_version", return_value={**ready, **changed}), \
                    patch.object(self.dag, "sleep") as pause:
                self.assertFalse(worker.serving_version_is_healthy(context, "conversion-fixture"))
                pause.assert_not_called()
        publisher.current = lambda: {"conversion_model_version": "rolled-back"}
        with patch.dict(sys.modules, {"mlops.model_versions": versions}), \
                patch.object(self.dag, "_read_serving_version") as probe:
            self.assertFalse(worker.serving_version_is_healthy(context, "conversion-fixture"))
            probe.assert_not_called()

    def test_invalid_poll_configuration_is_rejected_without_http(self):
        versions = ModuleType("mlops.model_versions")
        versions.configured_publisher = lambda _: self.publisher()
        for setting in ("0", "-1", "nan", "inf"):
            with self.subTest(setting=setting), patch.dict(sys.modules, {"mlops.model_versions": versions}), \
                    patch.dict(os.environ, {"MODEL_VERSION_WAIT_SECONDS": setting}), \
                    patch.object(self.dag, "_read_serving_version") as probe:
                with self.assertRaises(ValueError):
                    self.dag.PublishingWorker(object()).serving_version_is_healthy(
                        {"model": "conversion_model", "current_version": "conversion-old"}, "conversion-fixture")
                probe.assert_not_called()

    def test_real_http_old_version_then_new_version_is_observed_without_rollback(self):
        versions = ModuleType("mlops.model_versions")
        versions.configured_publisher = lambda _: self.publisher()
        self.replies = [
            {"conversion_model_version": "conversion-old", "bundle_sha256": "b" * 64},
            {"conversion_model_version": "conversion-fixture", "bundle_sha256": "a" * 64},
        ]
        with patch.dict(sys.modules, {"mlops.model_versions": versions}), \
                patch.dict(os.environ, {"MODEL_VERSION_WAIT_SECONDS": "2", "MODEL_VERSION_POLL_SECONDS": "0.01"}):
            self.assertTrue(self.dag.PublishingWorker(object()).serving_version_is_healthy(
                {"model": "conversion_model", "current_version": "conversion-old"}, "conversion-fixture"))
        self.assertEqual(len(self.requests), 2)
        self.assertTrue(all(token == "Bearer local-test-token" for _, token in self.requests))

    def test_publication_change_during_a_successful_http_response_is_not_healthy(self):
        versions = ModuleType("mlops.model_versions")
        publisher = self.publisher()
        pointer = publisher.current()
        remaining = [pointer, {**pointer, "conversion_model_version": "rolled-back"}]
        publisher.current = lambda: remaining.pop(0)
        versions.configured_publisher = lambda _: publisher
        with patch.dict(sys.modules, {"mlops.model_versions": versions}), \
                patch.object(self.dag, "_read_serving_version", return_value={
                    "conversion_model_version": "conversion-fixture", "bundle_sha256": "a" * 64,
                }):
            self.assertFalse(self.dag.PublishingWorker(object()).serving_version_is_healthy(
                {"model": "conversion_model", "current_version": "conversion-old"}, "conversion-fixture"))
        self.assertEqual(remaining, [])


    def rollback_publisher(self, name):
        field = f"{name}_version"
        previous = f"{name}-previous"
        pointer = {field: previous, "bundle_sha256": "a" * 64, "mlflow_version": "7"}
        production = SimpleNamespace(
            version=7, tags={"deploy_version": previous, "bundle_sha256": "a" * 64})
        publisher = SimpleNamespace(
            current=lambda: pointer, version_field=field, registered=name,
            registry=SimpleNamespace(get_model_version_by_alias=lambda *_: production),
            change=Mock(return_value=pointer),
        )
        versions = ModuleType("mlops.model_versions")
        versions.configured_publisher = lambda _: publisher
        training = SimpleNamespace(live_feature_version=lambda _: "1")
        context = {"model": name, "run_id": "rollback-fixture", "current_version": previous}
        return versions, publisher, self.dag.PublishingWorker(training), context

    def test_rollback_waits_for_real_http_previous_version_and_checksum(self):
        for name in ("rec_model", "conversion_model"):
            with self.subTest(model=name):
                versions, publisher, worker, context = self.rollback_publisher(name)
                previous = context["current_version"]
                candidate = f"{name}-failed"
                self.reply = publisher.current()
                self.replies = [
                    {f"{name}_version": candidate, "bundle_sha256": "b" * 64},
                    dict(self.reply),
                ]
                before = len(self.requests)
                with patch.dict(sys.modules, {"mlops.model_versions": versions}), \
                        patch.dict(os.environ, {
                            "MODEL_VERSION_WAIT_SECONDS": "2", "MODEL_VERSION_POLL_SECONDS": "0.01"}):
                    worker.rollback(context, candidate, previous)
                publisher.change.assert_called_once_with(
                    "rollback", context["run_id"], candidate, target_version=previous, live_feature="1")
                self.assertEqual(len(self.requests) - before, 2)
                self.assertTrue(all(
                    path == f"/internal/model-version/{name}" and token == "Bearer local-test-token"
                    for path, token in self.requests[before:]))
                self.assertEqual(context["current_version"], previous)

    def test_rollback_stale_api_expires_without_reporting_success(self):
        versions, publisher, worker, context = self.rollback_publisher("rec_model")
        self.reply = {"rec_model_version": "rec_model-failed", "bundle_sha256": "b" * 64}
        clock = [100.0]

        def pause(seconds):
            clock[0] += seconds

        with patch.dict(sys.modules, {"mlops.model_versions": versions}), \
                patch.object(self.dag, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(self.dag, "sleep", side_effect=pause), \
                patch.dict(os.environ, {
                    "MODEL_VERSION_WAIT_SECONDS": "10", "MODEL_VERSION_POLL_SECONDS": "4"}):
            with self.assertRaisesRegex(RuntimeError, "Rollback API"):
                worker.rollback(context, "rec_model-failed", context["current_version"])
        publisher.change.assert_called_once()
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(clock[0], 110.0)

    def test_rollback_wrong_checksum_or_production_alias_cannot_pass(self):
        for mismatch in ("api_checksum", "alias_version", "alias_checksum"):
            with self.subTest(mismatch=mismatch):
                versions, publisher, worker, context = self.rollback_publisher("rec_model")
                self.reply = dict(publisher.current())
                production = publisher.registry.get_model_version_by_alias()
                if mismatch == "api_checksum":
                    self.reply["bundle_sha256"] = "b" * 64
                elif mismatch == "alias_version":
                    production.version = 8
                else:
                    production.tags["bundle_sha256"] = "b" * 64
                with patch.dict(sys.modules, {"mlops.model_versions": versions}):
                    with self.assertRaisesRegex(RuntimeError, "Rollback API"):
                        worker.rollback(context, "rec_model-failed", context["current_version"])
                publisher.change.assert_called_once()
