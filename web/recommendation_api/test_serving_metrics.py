"""Verify Prometheus /metrics exposure, labels, exclusions, and multiprocess aggregation."""

import ast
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
from types import SimpleNamespace
from unittest.mock import Mock, patch

import uvicorn
from prometheus_client.parser import text_string_to_metric_families
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError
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


class FailureLogTests(unittest.TestCase):
    def test_fallback_and_coupon_failures_only(self):
        api = _load_main_module()
        state = {"request_id": "req-test", "is_fallback": True, "result_reason": "no_session"}
        with self.assertNoLogs(api.logger, "WARNING"):
            api._log_failure("/internal/recommendations", state, 200, 0.1)
            api._log_failure("/internal/screen/coupon", {"request_id": "req-test"}, 200, 0.1)
        req = SimpleNamespace(state=SimpleNamespace())
        with self.assertRaises(TimeoutError):
            with api.measure_stage(req, "relations"):
                raise TimeoutError("private-host")
        state.update(vars(req.state), result_reason="dependency_timeout")
        with self.assertLogs(api.logger, "WARNING") as logs:
            api._log_failure("/internal/recommendations", state, 200, 0.125)
            api._log_failure("/internal/screen/coupon", {
                "request_id": "req-test", "result_reason": "state_unavailable",
            }, 200, 0.125)
        self.assertIn("kind=recommendation stage=relations reason=dependency_timeout error=TimeoutError", logs.output[0])
        self.assertIn("kind=coupon stage=coupon_state reason=state_unavailable", logs.output[1])
        for line in logs.output:
            self.assertIn("request_id=req-test elapsed_ms=125 service=recommendation_api", line)
            self.assertNotIn("private-host", line)


class StageMetricsTests(unittest.TestCase):
    def test_interrupted_stages_are_timed_with_bounded_labels(self):
        from serving_metrics import measure_stage, ServingMetrics

        request = SimpleNamespace(state=SimpleNamespace())
        with self.assertRaises(TimeoutError), measure_stage(request, "relations"):
            raise TimeoutError()
        state = vars(request.state)
        state["stage_seconds"]["untrusted_id"] = 3
        metrics = ServingMetrics()
        key = ("rec_api_recommendation_stage_duration_seconds_count", frozenset({("stage", "relations")}))
        before = _parse_metrics(metrics.render()[0].decode()).get(key, 0)
        metrics.observe_request("/internal/recommendations", 503, 0.2, state)
        data = metrics.render()[0].decode()
        self.assertEqual(_parse_metrics(data)[key] - before, 1)
        self.assertNotIn("untrusted_id", data)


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

    @staticmethod
    def home_popular_payload(**changes):
        return {"source": "web", "page": "home", "popular_only": True,
                "request_purpose": "home_popular",
                "raw_session_id": "web-11111111-1111-4111-8111-111111111111", **changes}

    def assert_ratio_counters_unchanged(self, before, after):
        names = {"rec_api_recommendations_total", "rec_api_recommendation_fallbacks_total"}
        self.assertEqual({k:v for k,v in before.items() if k[0] in names},
                         {k:v for k,v in after.items() if k[0] in names})

    def test_home_popular_and_clock_timeout_exclude_both_ratio_counters_but_keep_latency(self):
        before = self.scrape()
        for changes, reason in (({}, "screen_requested_popular"),
                                ({"replay_status": "clock_unavailable", "clock_failure_reason": "redis_timeout"},
                                 "redis_timeout")):
            with self.subTest(reason=reason):
                status, _, raw = self.request("POST", "/internal/recommendations",
                    body=json.dumps(self.home_popular_payload(**changes)).encode())
                self.assertEqual(status, 200)
                self.assertTrue(json.loads(raw)["is_fallback"])
                self.assertEqual(json.loads(raw)["fallback_reason"], reason)
        after = self.scrape()
        self.assert_ratio_counters_unchanged(before, after)
        self.assertEqual(self._delta(before, after, "rec_api_request_duration_seconds_count",
                                    endpoint="recommendations", status_class="2xx"), 2)
        # A regular explicit popularity request still belongs to the existing ratio.
        status, _, _ = self.request("POST", "/internal/recommendations",
                                   body=json.dumps({"popular_only": True}).encode())
        self.assertEqual(status, 200)
        normal = self.scrape()
        self.assertEqual(self._delta(after, normal, "rec_api_recommendations_total",
                                    mode="fallback", source="web"), 1)
        self.assertEqual(self._delta(after, normal, "rec_api_recommendation_fallbacks_total",
                                    reason="screen_requested_popular"), 1)

    def test_home_popular_purpose_is_retained_before_registry_and_clock_early_fallbacks(self):
        cases = (
            ("registry", RedisTimeoutError("fixture"), "redis_timeout"),
            ("clock", RedisTimeoutError("fixture"), "redis_timeout"),
            ("clock", TimeoutError("fixture"), "dependency_timeout"),
            ("clock", self.api.PersonalizationSkipped("bundle_unavailable"), "bundle_unavailable"),
        )
        before = self.scrape()
        for stage, error, reason in cases:
            with self.subTest(stage=stage, reason=reason):
                target = (patch.object(self.app.state, "request_bundles",
                                       SimpleNamespace(pin=Mock(side_effect=error)), create=True)
                          if stage == "registry" else patch.object(self.api, "_observe_clock", side_effect=error))
                metrics = self.app.state.serving_metrics
                recorded = threading.Event()
                original = metrics.observe_request

                def record(*args):
                    original(*args)
                    recorded.set()

                with target, patch.object(metrics, "observe_request", side_effect=record) as observe:
                    status, _, raw = self.request("POST", "/internal/recommendations",
                        body=json.dumps(self.home_popular_payload()).encode())
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(raw)["fallback_reason"], reason)
                    # HTTP bytes may arrive before the server's middleware finally runs.
                    self.assertTrue(recorded.wait(2))
                    self.assertEqual(observe.call_args.args[3]["request_purpose"], "home_popular")
        after = self.scrape()
        self.assert_ratio_counters_unchanged(before, after)
        self.assertEqual(self._delta(before, after, "rec_api_request_duration_seconds_count",
                                    endpoint="recommendations", status_class="2xx"), len(cases))

    def test_home_popular_error_preserves_purpose_and_records_only_http_latency(self):
        before = self.scrape()
        metrics = self.app.state.serving_metrics
        with patch.object(self.api, "_observe_clock", side_effect=ValueError("fixture")), \
                patch.object(metrics, "observe_request", wraps=metrics.observe_request) as observe:
            status, _, _ = self.request("POST", "/internal/recommendations",
                body=json.dumps(self.home_popular_payload()).encode())
            self.assertEqual(status, 500)
            self.assertEqual(observe.call_args.args[3]["request_purpose"], "home_popular")
        after = self.scrape()
        self.assert_ratio_counters_unchanged(before, after)
        self.assertEqual(self._delta(before, after, "rec_api_request_duration_seconds_count",
                                    endpoint="recommendations", status_class="5xx"), 1)

    def test_home_popular_rejects_invalid_purpose_or_screen_context(self):
        before = self.scrape()
        changes = ({"request_purpose": "other"}, {"request_purpose": 1}, {"page": "list"},
                   {"page": "detail"}, {"popular_only": False}, {"source": "replay"},
                   {"source": "loadtest"}, {"raw_session_id": None})
        for changed in changes:
            with self.subTest(changed=changed):
                status, _, _ = self.request("POST", "/internal/recommendations",
                    body=json.dumps(self.home_popular_payload(**changed)).encode())
                self.assertEqual(status, 422)
        after = self.scrape()
        self.assert_ratio_counters_unchanged(before, after)
        self.assertEqual(self._delta(before, after, "rec_api_request_duration_seconds_count",
                                    endpoint="recommendations", status_class="4xx"), len(changes))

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


def _audit_fallback_reasons_in_source(source, filename, allowed_reasons, fallback_reason_cls):
    tree = ast.parse(source, filename=filename)
    discovered = set()

    def _is_passthrough_fallback_arg(node):
        if isinstance(node, ast.Attribute) and node.attr == "reason":
            return True
        return (
            isinstance(node, ast.Attribute)
            and node.attr == "__name__"
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "type"
        )

    def _resolve_expr(node, local_values):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "FallbackReason"
        ):
            if not hasattr(fallback_reason_cls, node.attr):
                raise AssertionError(f"Unknown FallbackReason.{node.attr} in {filename}:{node.lineno}")
            value = getattr(fallback_reason_cls, node.attr)
            if not isinstance(value, str):
                raise AssertionError(f"Non-string FallbackReason.{node.attr} in {filename}:{node.lineno}")
            return {value}
        if isinstance(node, ast.IfExp):
            return _resolve_expr(node.body, local_values) | _resolve_expr(node.orelse, local_values)
        if isinstance(node, ast.Name) and node.id in local_values:
            resolved = set()
            for assigned in local_values[node.id]:
                resolved |= _resolve_expr(assigned, local_values)
            return resolved
        raise AssertionError(f"Unresolvable fallback reason {ast.dump(node)} in {filename}:{node.lineno}")

    def _collect_local_values(scope_node):
        values = {}
        for child in ast.walk(scope_node):
            if child is not scope_node and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.Assign):
                for target in child.targets:
                    if isinstance(target, ast.Name):
                        values.setdefault(target.id, []).append(child.value)
            elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name) and child.value is not None:
                values.setdefault(child.target.id, []).append(child.value)
        return values

    def _scan_scope(scope_node):
        nonlocal discovered
        local_values = _collect_local_values(scope_node)
        for child in ast.walk(scope_node):
            if child is not scope_node and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _scan_scope(child)
                continue
            if not isinstance(child, ast.Call) or not isinstance(child.func, ast.Name):
                continue
            reason_node = None
            if child.func.id == "PersonalizationSkipped":
                reason_node = child.args[0] if child.args else next(
                    (kw.value for kw in child.keywords if kw.arg == "reason"), None
                )
            elif child.func.id == "_fallback":
                reason_node = child.args[1] if len(child.args) > 1 else next(
                    (kw.value for kw in child.keywords if kw.arg == "reason"), None
                )
                if reason_node is not None and _is_passthrough_fallback_arg(reason_node):
                    continue
            if reason_node is None:
                continue
            reasons = _resolve_expr(reason_node, local_values)
            unlisted = reasons - allowed_reasons
            if unlisted:
                raise AssertionError(
                    f"Unregistered fallback reason(s) {sorted(unlisted)} in {filename}:{child.lineno}"
                )
            discovered |= reasons

    _scan_scope(tree)
    return discovered


class FallbackReasonRegistryTests(unittest.TestCase):
    def test_all_production_fallback_reasons_are_registered(self):
        import serving_metrics
        import serving_tasks

        self.assertIs(serving_metrics.FALLBACK_REASONS, serving_tasks.FALLBACK_REASONS)
        api_dir = Path(__file__).resolve().parent
        discovered = set()
        for path in sorted(api_dir.rglob("*.py")):
            if path.name.startswith("test_"):
                continue
            source = path.read_text(encoding="utf-8")
            discovered |= _audit_fallback_reasons_in_source(
                source,
                str(path.relative_to(api_dir)),
                serving_metrics.FALLBACK_REASONS,
                serving_tasks.FallbackReason,
            )
        self.assertEqual(discovered, serving_metrics.FALLBACK_REASONS)

    def test_fallback_reason_audit_fails_on_unregistered_reason(self):
        import serving_metrics
        import serving_tasks

        bad_snippets = (
            "def f():\n    raise PersonalizationSkipped('unregistered_reason')\n",
            "def f(request):\n    return _fallback(request, 'unregistered_reason')\n",
            "def f():\n    raise PersonalizationSkipped(FallbackReason.MISSING_ATTR)\n",
        )
        for snippet in bad_snippets:
            with self.subTest(snippet=snippet), self.assertRaises(AssertionError):
                _audit_fallback_reasons_in_source(
                    snippet,
                    "<snippet>",
                    serving_metrics.FALLBACK_REASONS,
                    serving_tasks.FallbackReason,
                )

    def test_every_allowed_fallback_reason_is_labeled_without_other(self):
        import serving_metrics

        metrics = serving_metrics.ServingMetrics()
        before_body, _ = metrics.render()
        before = _parse_metrics(before_body.decode("utf-8"))
        for reason in sorted(serving_metrics.FALLBACK_REASONS):
            metrics.observe_request(
                "/internal/recommendations",
                200,
                0.01,
                {"is_fallback": True, "fallback_reason": reason, "payload": {"source": "web"}},
            )
        body, _ = metrics.render()
        samples = _parse_metrics(body.decode("utf-8"))
        for reason in serving_metrics.FALLBACK_REASONS:
            key = ("rec_api_recommendation_fallbacks_total", frozenset({("reason", reason)}))
            self.assertEqual(
                samples.get(key, 0.0) - before.get(key, 0.0),
                1.0,
                f"Expected fallback reason {reason!r} to be exported individually",
            )
        other_key = ("rec_api_recommendation_fallbacks_total", frozenset({("reason", "other")}))
        self.assertEqual(samples.get(other_key, 0.0) - before.get(other_key, 0.0), 0.0)

        metrics.observe_request(
            "/internal/recommendations",
            200,
            0.01,
            {"is_fallback": True, "fallback_reason": "OperationalError", "payload": {"source": "web"}},
        )
        after_body, _ = metrics.render()
        after_samples = _parse_metrics(after_body.decode("utf-8"))
        self.assertEqual(
            after_samples.get(other_key, 0.0) - samples.get(other_key, 0.0),
            1.0,
        )


class ServingMetricsEnvGuardTests(unittest.TestCase):
    def test_empty_multiproc_dir_env_uses_single_process_mode(self):
        repo_dir = str(Path(__file__).resolve().parent)
        cases = (
            {"PROMETHEUS_MULTIPROC_DIR": ""},
            {"PROMETHEUS_MULTIPROC_DIR": "   "},
            {"prometheus_multiproc_dir": ""},
        )
        script = (
            "import sys\n"
            f"sys.path.insert(0, {repo_dir!r})\n"
            "from serving_metrics import ServingMetrics\n"
            "m = ServingMetrics()\n"
            "m.observe_request('/internal/recommendations', 200, 0.02, "
            "{'is_fallback': True, 'fallback_reason': 'overloaded', 'payload': {'source': 'web'}})\n"
            "m.observe_request('/internal/conversion-predictions', 200, 0.01, {})\n"
            "body, _ = m.render()\n"
            "m.mark_process_dead()\n"
            "print(body.decode('utf-8'), end='')\n"
        )
        for overrides in cases:
            with self.subTest(overrides=overrides), tempfile.TemporaryDirectory() as tmpdir:
                env = {k: v for k, v in os.environ.items() if k.lower() != "prometheus_multiproc_dir"}
                env.update(overrides)
                rendered = subprocess.run(
                    [sys.executable, "-c", script],
                    cwd=tmpdir,
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout
                self.assertEqual(list(Path(tmpdir).iterdir()), [])
                samples = _parse_metrics(rendered)
                self.assertEqual(
                    samples[("rec_api_recommendation_fallbacks_total", frozenset({("reason", "overloaded")}))],
                    1.0,
                )
                self.assertEqual(
                    samples[("rec_api_request_duration_seconds_count",
                             frozenset({("endpoint", "conversion_predictions"), ("status_class", "2xx")}))],
                    1.0,
                )


if __name__ == "__main__":
    unittest.main()
