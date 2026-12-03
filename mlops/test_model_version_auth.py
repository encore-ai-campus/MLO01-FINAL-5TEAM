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
from unittest.mock import patch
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
                body = json.dumps(test.reply).encode()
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
