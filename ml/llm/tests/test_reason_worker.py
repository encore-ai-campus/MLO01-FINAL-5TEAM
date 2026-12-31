"""Synthetic inputs only. The HTTP boundary is replaced before any connection."""
from hashlib import sha256
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from ml.llm.tests import home_chat_checks as chat


class ReasonWorkerTests(TestCase):
    def setUp(self):
        from ml.llm import reason_worker as worker
        self.worker = worker
        self.fixture = chat.ChatChecks()
        self.fixture.setUp()
        self.conn = Mock()
        p = patch.object(worker, "HTTPSConnection", return_value=self.conn)
        self.connect = p.start()
        self.addCleanup(p.stop)
        self.reply = self.conn.getresponse.return_value
        self.reply.status = 200
        self.reply.read.return_value = json.dumps(chat.response("ok")).encode()
        self.env = dict(RUNPOD_API_KEY="test-only", RUNPOD_ENDPOINT_ID="demo1")
        self.req = {"model": "base"}

    def call(self):
        return self.worker.complete(self.req, self.env)

    def test_post_to_exact_host(self):
        self.assertEqual(json.loads(self.call())["model"], "base")
        self.assertEqual(self.connect.call_args.args[0], "demo1.api.runpod.ai")
        self.assertEqual(self.conn.request.call_args.args[:2], ("POST", "/v1/chat/completions"))
        self.conn.close.assert_called_once()

    def test_redirect_and_service_errors_never_retry(self):
        for code in [302, 401, 429, 500]:
            self.reply.status = code
            with self.assertRaises(RuntimeError):
                self.call()
        self.assertEqual(self.conn.request.call_count, 4)

    def test_reject_host_injection(self):
        for candidate in ["", "a/b", "demo.example", "a@foo", "a:8080"]:
            self.env["RUNPOD_ENDPOINT_ID"] = candidate
            with self.assertRaises(ValueError):
                self.call()
        self.connect.assert_not_called()

    def test_timeout_closes_connection(self):
        self.conn.getresponse.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.call()
        self.conn.close.assert_called_once()
        self.conn.request.assert_called_once()

    def test_reject_oversized_response(self):
        self.reply.read.return_value = b"x" * (2**20 + 1)
        with self.assertRaises(ValueError):
            self.call()

    def test_wrong_pin(self):
        with self.assertRaises(ValueError):
            self.worker.load_plan(b"{}", sha256(b"changed").hexdigest())

    def test_changed_settings_cannot_use_same_generation(self):
        from ml.llm.home_chat import ChatPlan
        obj = dict(model={"model": "base"}, home=dict(
            service_deployment="new", service_generation_version=ChatPlan("base", "old", 96, 0).version,
            params=dict(model="base", max_tokens=96, temperature=0), adapter=None))
        raw = json.dumps(obj).encode()
        with self.assertRaises(ValueError):
            self.worker.load_plan(raw, sha256(raw).hexdigest())

    def test_waiting_never_publishes(self):
        publish = Mock()
        source = self.worker.DayInput("test", {"status": "waiting"}, b"{}", "a" * 64)
        with self.assertRaises(ValueError):
            self.worker.execute(source, self.fixture.data.rows, self.fixture.plan,
                                self.fixture.sources, publish)
        publish.assert_not_called()
        self.connect.assert_not_called()
