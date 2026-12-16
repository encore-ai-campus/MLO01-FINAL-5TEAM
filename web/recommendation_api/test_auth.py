"""Exercise authentication and fallback through the real HTTP route on loopback."""
import importlib.util
import json
import socket
import threading
import time
import unittest
from contextlib import asynccontextmanager
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import uvicorn
from redis.exceptions import ConnectionError as RedisConnectionError


class RecommendationAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        spec = importlib.util.spec_from_file_location("recommendation_auth_under_test", Path(__file__).with_name("main.py"))
        api = importlib.util.module_from_spec(spec)
        with patch.object(Path, "read_bytes", return_value=b"unit-token"):
            spec.loader.exec_module(api)

        @asynccontextmanager
        async def offline(app):
            yield

        cls.app = api.create_app(lifespan=offline)
        listener = socket.socket()
        cls.addClassCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        cls.port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(cls.app, log_config=None, access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)

        def shutdown():
            server.should_exit = True
            thread.join(5)
            if thread.is_alive():
                raise RuntimeError("Test HTTP server failed to stop")

        thread.start()
        cls.addClassCleanup(shutdown)
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(.01)
        if not server.started:
            raise RuntimeError("Test HTTP server failed to start")

    def post(self, bearer=None, request_id=None, body=b""):
        headers = {"Content-Type": "application/json"}
        if bearer is not None:
            headers["Authorization"] = bearer
        if request_id is not None:
            headers["X-Request-ID"] = request_id
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/internal/recommendations", body=body, headers=headers)
            response = conn.getresponse()
            return response.status, response.headers, json.load(response)
        finally:
            conn.close()

    def assert_fallback(self, request_id, status, headers, result):
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_all("X-Request-ID"), [request_id])
        self.assertEqual(result["request_id"], request_id)
        self.assertEqual(result["status"], "fallback")
        self.assertIs(result["is_fallback"], True)
        self.assertTrue(result["recommendations"])
        self.assertEqual(result["recommendations"], [item["product_id"] for item in result["items"]])

    def test_valid_bearer_without_serving_resources_returns_populated_fallback(self):
        request_id = str(uuid4())
        self.assert_fallback(request_id, *self.post("Bearer unit-token", request_id))

    def test_missing_wrong_or_non_bearer_credentials_are_denied_before_body_validation(self):
        for token in (None, "Bearer wrong", "Basic unit-token"):
            with self.subTest(token=token):
                request_id = str(uuid4())
                status, headers, data = self.post(token, request_id, b"invalid payload")
                self.assertEqual(status, 401)
                self.assertEqual(headers["WWW-Authenticate"], "Bearer")
                self.assertEqual(headers.get_all("X-Request-ID"), [request_id])
                self.assertNotIn("recommendations", data)

    def test_generates_request_id_when_absent_and_rejects_malformed_id(self):
        status, headers, result = self.post("Bearer unit-token")
        self.assert_fallback(str(UUID(headers["X-Request-ID"])), status, headers, result)
        status, headers, _ = self.post("Bearer unit-token", "invalid-id")
        self.assertEqual(status, 422)
        self.assertEqual(len(headers.get_all("X-Request-ID")), 1)
        self.assertEqual(str(UUID(headers["X-Request-ID"])), headers["X-Request-ID"])

    def test_authorized_malformed_body_and_limits_return_422(self):
        for body in (b"{", b'{"limit": 0}', b'{"category_key": []}'):
            with self.subTest(body=body):
                request_id = str(uuid4())
                status, headers, _ = self.post("Bearer unit-token", request_id, body)
                self.assertEqual(status, 422)
                self.assertEqual(headers["X-Request-ID"], request_id)

    def test_redis_read_failure_returns_filtered_cards(self):
        class WarmRegistry:
            def pin(self):
                return object()

        async def redis_unavailable(request, payload, bundle):
            raise RedisConnectionError("fixture")

        initial = self.post("Bearer unit-token")[2]["recommendations"][0]
        payload = json.dumps({"excluded_ids": [initial], "limit": 2}).encode()
        request_id = str(uuid4())
        with patch.multiple(self.app.state, create=True, request_bundles=WarmRegistry(),
                            read_session_inputs=redis_unavailable, interest_item_ids=lambda _: [],
                            rank_recommendations=lambda *_: self.fail("Redis failed before ranking")):
            reply = self.post("Bearer unit-token", request_id, payload)
        self.assert_fallback(request_id, *reply)
        self.assertEqual(len(reply[2]["recommendations"]), 2)
        self.assertNotIn(initial, reply[2]["recommendations"])

    def test_all_base_products_excluded_still_returns_one_card_after_redis_failure(self):
        class WarmRegistry:
            def pin(self):
                return object()

        async def redis_unavailable(request, payload, bundle):
            raise RedisConnectionError("fixture")

        original = self.app.state.fallback.recommend("all-products", limit=200)
        excluded = list(map(int, original["recommendations"]))
        with patch.multiple(self.app.state, create=True, request_bundles=WarmRegistry(),
                            read_session_inputs=redis_unavailable, interest_item_ids=lambda _: [],
                            rank_recommendations=lambda *_: self.fail("Redis failed before ranking")):
            for limit in (1, 10):
                with self.subTest(limit=limit):
                    request_id = str(uuid4())
                    payload = json.dumps({"excluded_ids": excluded, "current_product_id": excluded[0],
                                          "limit": limit}).encode()
                    reply = self.post("Bearer unit-token", request_id, payload)
                    self.assert_fallback(request_id, *reply)
                    self.assertEqual(reply[2]["recommendations"], [original["recommendations"][1]])
                    self.assertEqual(reply[2]["items"], [dict(original["items"][1], rank=1)])
                    self.assertEqual(reply[2]["rec_model_version"], original["rec_model_version"])
                    self.assertEqual(reply[2]["feature_as_of_at"], original["feature_as_of_at"])
