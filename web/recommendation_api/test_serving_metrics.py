"""Verify Prometheus /metrics exposure, labels, exclusions, and multiprocess aggregation."""

import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import asynccontextmanager
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import uvicorn
from prometheus_client.parser import text_string_to_metric_families
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.requests import ClientDisconnect


def _load_main_module(module_name="recommendation_metrics_under_test"):
    spec = importlib.util.spec_from_file_location(module_name, Path(__file__).with_name("main.py"))
    module = importlib.util.module_from_spec(spec)
    with patch.object(Path, "read_bytes", return_value=b"unit-token"):
        spec.loader.exec_module(module)
    return module


def _parse_metrics(body_text):
    samples = {}
    for family in text_string_to_metric_families(body_text):
        for sample in family.samples:
            samples[(sample.name, frozenset(sample.labels.items()))] = sample.value
    return samples


class ServingMetricsHttpTests(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.api = _load_main_module()

        @asynccontextmanager
        async def offline(app):
            yield

        self.app = self.api.create_app(lifespan=offline)
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        self.port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(self.app, log_config=None, access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)

        def shutdown():
            server.should_exit = True
            thread.join(5)
            if thread.is_alive():
                raise RuntimeError("Test HTTP server failed to stop")

        thread.start()
        self.addCleanup(shutdown)
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        if not server.started:
            raise RuntimeError("Test HTTP server failed to start")

    def request(self, method, path, *, bearer="Bearer unit-token", body=None):
        headers = {}
        if bearer is not None:
            headers["Authorization"] = bearer
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            return response.status, response.headers, raw.decode("utf-8")
        finally:
            conn.close()

    def scrape(self):
        status, headers, body = self.request("GET", "/metrics", bearer=None)
        self.assertEqual(status, 200)
        self.assertIn("text/plain", headers["Content-Type"])
        return _parse_metrics(body)

    @staticmethod
    def _delta(before, after, name, **labels):
        key = (name, frozenset(labels.items()))
        return after.get(key, 0.0) - before.get(key, 0.0)

    def test_metrics_endpoint_is_unauthenticated_and_excluded_from_duration(self):
        before = self.scrape()
        after = self.scrape()
        before_durations = {k: v for k, v in before.items() if k[0] == "rec_api_request_duration_seconds_count"}
        after_durations = {k: v for k, v in after.items() if k[0] == "rec_api_request_duration_seconds_count"}
        self.assertEqual(before_durations, after_durations)

    def test_personalized_fallback_and_unknown_reason_metrics(self):
        before = self.scrape()

        class WarmRegistry:
            def pin(self):
                return object()

        async def read_session(request, payload, bundle):
            return {"session_id": "sess-1", "user_id": "u-1"}

        async def fake_neighbors(pool, bundle, ids, request_id):
            return [(101, 0.9)]

        def fake_rank(bundle, snapshot, rows):
            return {"recommendations": [101], "items": [{"item_id": 101, "rank": 1}],
                    "ranking_mode": "personalized", "candidate_count": 1}

        with (patch.object(self.api, "read_neighbors_async", side_effect=fake_neighbors),
              patch.multiple(self.app.state, create=True, request_bundles=WarmRegistry(),
                             relation_pool=object(), read_session_inputs=read_session,
                             interest_item_ids=lambda _: [101], rank_recommendations=fake_rank)):
            status, _, _ = self.request(
                "POST", "/internal/recommendations",
                body=json.dumps({"source": "replay", "limit": 1}).encode(),
            )
            self.assertEqual(status, 200)

        status, _, _ = self.request(
            "POST", "/internal/recommendations",
            body=json.dumps({"source": "web", "popular_only": True, "limit": 2}).encode(),
        )
        self.assertEqual(status, 200)

        async def broken_redis(request, payload, bundle):
            raise RedisConnectionError("fixture")

        with patch.multiple(self.app.state, create=True, request_bundles=WarmRegistry(),
                            read_session_inputs=broken_redis, interest_item_ids=lambda _: [],
                            rank_recommendations=lambda *_: self.fail("should not rank")):
            status, _, _ = self.request(
                "POST", "/internal/recommendations",
                body=json.dumps({"source": "loadtest", "limit": 2}).encode(),
            )
            self.assertEqual(status, 200)

        after = self.scrape()
        self.assertEqual(
            self._delta(before, after, "rec_api_request_duration_seconds_count",
                        endpoint="recommendations", status_class="2xx"),
            3.0,
        )
        self.assertEqual(
            self._delta(before, after, "rec_api_request_duration_seconds_bucket",
                        endpoint="recommendations", status_class="2xx", le="+Inf"),
            3.0,
        )
        self.assertGreater(
            self._delta(before, after, "rec_api_request_duration_seconds_sum",
                        endpoint="recommendations", status_class="2xx"),
            0.0,
        )

        self.assertEqual(
            self._delta(before, after, "rec_api_recommendations_total",
                        mode="personalized", source="replay"),
            1.0,
        )
        self.assertEqual(
            self._delta(before, after, "rec_api_recommendations_total",
                        mode="fallback", source="web"),
            1.0,
        )
        self.assertEqual(
            self._delta(before, after, "rec_api_recommendations_total",
                        mode="fallback", source="loadtest"),
            1.0,
        )
        self.assertEqual(
            self._delta(before, after, "rec_api_recommendation_fallbacks_total",
                        reason="screen_requested_popular"),
            1.0,
        )
        self.assertEqual(
            self._delta(before, after, "rec_api_recommendation_fallbacks_total",
                        reason="other"),
            1.0,
        )

    def test_omitted_source_defaults_to_web(self):
        before = self.scrape()
        status, _, _ = self.request(
            "POST", "/internal/recommendations",
            body=json.dumps({"popular_only": True, "limit": 2}).encode(),
        )
        self.assertEqual(status, 200)
        after = self.scrape()
        self.assertEqual(
            self._delta(before, after, "rec_api_recommendations_total",
                        mode="fallback", source="web"),
            1.0,
        )
        self.assertEqual(
            self._delta(before, after, "rec_api_recommendations_total",
                        mode="fallback", source="unknown"),
            0.0,
        )

    def test_401_422_and_499_excluded_from_fallback_ratio(self):
        before = self.scrape()

        status, _, _ = self.request("POST", "/internal/recommendations", bearer=None, body=b"{}")
        self.assertEqual(status, 401)

        status, _, _ = self.request("POST", "/internal/recommendations", body=b'{"limit": 0}')
        self.assertEqual(status, 422)

        class WarmRegistry:
            def pin(self):
                return object()

        async def disconnected_read(request, payload, bundle):
            raise ClientDisconnect()

        with patch.multiple(self.app.state, create=True, request_bundles=WarmRegistry(),
                            read_session_inputs=disconnected_read, interest_item_ids=lambda _: [],
                            rank_recommendations=lambda *_: self.fail("should not rank")):
            status, _, _ = self.request("POST", "/internal/recommendations", body=b"{}")
            self.assertEqual(status, 499)

        after = self.scrape()
        self.assertEqual(
            self._delta(before, after, "rec_api_request_duration_seconds_count",
                        endpoint="recommendations", status_class="4xx"),
            2.0,
        )
        self.assertEqual(
            self._delta(before, after, "rec_api_request_duration_seconds_count",
                        endpoint="recommendations", status_class="499"),
            1.0,
        )
        before_recs = {k: v for k, v in before.items() if k[0] == "rec_api_recommendations_total"}
        after_recs = {k: v for k, v in after.items() if k[0] == "rec_api_recommendations_total"}
        self.assertEqual(before_recs, after_recs)

    def test_conversion_predictions_duration_recorded(self):
        import conversion_predictions

        before = self.scrape()

        async def fake_save(request, fields, raw_inputs, *, deadline=None):
            request.state.conversion_input_conflict = False
            return {"status": "ok"}

        valid_event = {
            "schema_version": "2",
            "source": "test",
            "replay_run_id": None,
            "user_id": "u-1",
            "raw_session_id": "rs-1",
            "session_id": "s-1",
            "event_id": "e-1",
            "sequence": 1,
            "event_type": "cart",
            "occurred_at": "2026-12-07T00:00:00.000Z",
            "replay_clock_at": "2026-12-07T00:00:00.000Z",
            "produced_at": "2026-12-07T00:00:00.000Z",
        }
        with patch.object(conversion_predictions, "save", side_effect=fake_save):
            status, _, _ = self.request(
                "POST", "/internal/conversion-predictions",
                body=json.dumps(valid_event).encode(),
            )
            self.assertEqual(status, 200)

        status, _, _ = self.request("POST", "/internal/conversion-predictions", body=b"{}")
        self.assertEqual(status, 422)

        after = self.scrape()
        self.assertEqual(
            self._delta(before, after, "rec_api_request_duration_seconds_count",
                        endpoint="conversion_predictions", status_class="2xx"),
            1.0,
        )
        self.assertEqual(
            self._delta(before, after, "rec_api_request_duration_seconds_count",
                        endpoint="conversion_predictions", status_class="4xx"),
            1.0,
        )
        before_recs = {k: v for k, v in before.items() if k[0] == "rec_api_recommendations_total"}
        after_recs = {k: v for k, v in after.items() if k[0] == "rec_api_recommendations_total"}
        self.assertEqual(before_recs, after_recs)


class ServingMetricsMultiprocessTests(unittest.TestCase):
    def test_multiprocess_aggregation_across_two_workers(self):
        repo_dir = str(Path(__file__).resolve().parent)
        with tempfile.TemporaryDirectory() as tmpdir:
            env = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": tmpdir}
            worker_one = (
                "from serving_metrics import ServingMetrics\n"
                "m = ServingMetrics()\n"
                "m.observe_request('/internal/recommendations', 200, 0.015, {'is_fallback': False, 'payload': {'source': 'web'}})\n"
                "m.observe_request('/internal/recommendations', 200, 0.025, {'is_fallback': False, 'payload': {'source': 'web'}})\n"
                "m.observe_request('/internal/recommendations', 200, 0.080, {'is_fallback': True, 'fallback_reason': 'redis_timeout', 'payload': {'source': 'web'}})\n"
            )
            worker_two = (
                "from serving_metrics import ServingMetrics\n"
                "m = ServingMetrics()\n"
                "m.observe_request('/internal/recommendations', 200, 0.030, {'is_fallback': False, 'payload': {'source': 'replay'}})\n"
                "m.observe_request('/internal/recommendations', 200, 0.120, {'is_fallback': True, 'fallback_reason': 'deadline', 'payload': {'source': 'loadtest'}})\n"
                "m.observe_request('/internal/conversion-predictions', 200, 0.045, {})\n"
                "m.mark_process_dead()\n"
            )
            reader = (
                "from serving_metrics import ServingMetrics\n"
                "body, _ = ServingMetrics().render()\n"
                "print(body.decode('utf-8'), end='')\n"
            )
            for script in (worker_one, worker_two):
                subprocess.run([sys.executable, "-c", script], cwd=repo_dir, env=env, check=True)
            rendered = subprocess.run(
                [sys.executable, "-c", reader],
                cwd=repo_dir, env=env, check=True, capture_output=True, text=True,
            ).stdout

        samples = _parse_metrics(rendered)
        self.assertEqual(
            samples[("rec_api_recommendations_total", frozenset({("mode", "personalized"), ("source", "web")}))],
            2.0,
        )
        self.assertEqual(
            samples[("rec_api_recommendations_total", frozenset({("mode", "personalized"), ("source", "replay")}))],
            1.0,
        )
        self.assertEqual(
            samples[("rec_api_recommendations_total", frozenset({("mode", "fallback"), ("source", "web")}))],
            1.0,
        )
        self.assertEqual(
            samples[("rec_api_recommendations_total", frozenset({("mode", "fallback"), ("source", "loadtest")}))],
            1.0,
        )
        self.assertEqual(
            samples[("rec_api_recommendation_fallbacks_total", frozenset({("reason", "redis_timeout")}))],
            1.0,
        )
        self.assertEqual(
            samples[("rec_api_recommendation_fallbacks_total", frozenset({("reason", "deadline")}))],
            1.0,
        )
        self.assertEqual(
            samples[("rec_api_request_duration_seconds_count",
                     frozenset({("endpoint", "recommendations"), ("status_class", "2xx")}))],
            5.0,
        )
        self.assertEqual(
            samples[("rec_api_request_duration_seconds_count",
                     frozenset({("endpoint", "conversion_predictions"), ("status_class", "2xx")}))],
            1.0,
        )


if __name__ == "__main__":
    unittest.main()
