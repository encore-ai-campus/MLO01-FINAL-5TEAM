"""Offline failure boundaries for #205; real Redis restart checks run separately.

Transport errors and stored recovery markers are controlled test doubles. The
ASGI route, request deadline, fallback selection and counters are production code.
"""
import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError

import online_session
from online_candidates import CandidateInputs
import screen_state


_SPEC = importlib.util.spec_from_file_location("recommendation_redis_failover_main", Path(__file__).with_name("main.py"))
api = importlib.util.module_from_spec(_SPEC)
with patch.object(Path, "read_bytes", return_value=b"redis-test-token"):
    _SPEC.loader.exec_module(api)


class RecoveryStore:
    def __init__(self, *, db=0, replay_run_id="replay-205"):
        self.connection_pool = SimpleNamespace(connection_kwargs={"db": db})
        self.identity = "redis-current"
        self.marker = self.ready_marker(replay_run_id)
        self.error = None

    def ready_marker(self, replay_run_id):
        return {
            "redis_run_id": self.identity, "checked_at": "2026-12-04T01:02:03Z",
            "replay_run_id": replay_run_id or "",
        }

    def pipeline(self, transaction=True):
        store = self

        class Pipeline:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def info(self, section):
                return self

            def hgetall(self, key):
                return self

            async def execute(self):
                if store.error is not None:
                    raise store.error
                return [{"run_id": store.identity}, dict(store.marker)]

        return Pipeline()


async def call_recommendations(app, payload):
    raw = json.dumps(payload).encode()
    sent_body = False
    complete = asyncio.Event()
    messages = []

    async def receive():
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await complete.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            complete.set()

    await app({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "path": "/internal/recommendations", "query_string": b"",
        "headers": [(b"authorization", b"Bearer redis-test-token"), (b"content-type", b"application/json")],
        "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 8000), "scheme": "http",
    }, receive, send)
    status = next(message["status"] for message in messages if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    return status, json.loads(body)


class RedisFailureRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = RecoveryStore()

        @asynccontextmanager
        async def offline(app):
            state = app.state
            state.online_stores = {0: self.store}
            state.feature_definition_version = "1"
            state.request_bundles = SimpleNamespace(pin=lambda: object())
            state.relation_pool = object()
            state.read_session_inputs = online_session.read_session_inputs
            state.interest_item_ids = lambda snapshot: [1001]
            state.rank_recommendations = MagicMock(return_value={
                "recommendations": ["1002"], "ranking_mode": "personalized",
            })
            yield

        self.app = api.create_app(offline)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.app.state.request_timeout = .3
        self.payload = {
            "source": "web", "replay_status": "replaying", "replay_run_id": "replay-205",
            "replay_at": "2019-11-05T12:00:00Z", "raw_session_id": "web-test",
            "pending": False, "last_action_position": {"run_id": "replay-205", "partition": 0, "offset": 1},
        }
        self.read = self.enterContext(patch.object(
            online_session, "_read_consistent", AsyncMock(return_value=(None, None, None)),
        ))
        self.enterContext(patch.object(online_session, "_build_snapshot", return_value={
            "session_id": "session-205", "replay_run_id": "replay-205",
            "processed_position": {"run_id": "replay-205", "partition": 0, "offset": 1},
        }))
        self.neighbors = self.enterContext(patch.object(api, "read_neighbors_async", AsyncMock(return_value={})))

    async def assert_fallback(self, reason):
        status, body = await call_recommendations(self.app, self.payload)
        self.assertEqual(status, 200)
        self.assertIs(body["is_fallback"], True)
        self.assertEqual(body["fallback_reason"], reason)
        self.assertTrue(body["recommendations"])
        return body

    async def test_missing_and_persisted_old_marker_block_until_same_process_is_verified(self):
        self.store.marker = {}
        await self.assert_fallback("redis_not_ready")
        self.store.marker = self.store.ready_marker("replay-205")
        self.store.identity = "redis-after-restart"
        await self.assert_fallback("redis_not_ready")
        self.read.assert_not_awaited()
        self.app.state.rank_recommendations.assert_not_called()
        self.store.marker = self.store.ready_marker("replay-205")
        status, body = await call_recommendations(self.app, self.payload)
        self.assertEqual(status, 200)
        self.assertIs(body["is_fallback"], False)
        self.assertEqual(body["recommendations"], ["1002"])
        self.assertEqual(self.app.state.timeout_counts["redis_not_ready"], 2)
        self.assertEqual(self.app.state.timeout_counts["total"], 2)

    async def test_connection_refusal_and_redis_timeout_have_distinct_reasons_and_counters(self):
        self.store.error = RedisConnectionError("connection refused")
        await self.assert_fallback("feature_store_unavailable")
        self.assertEqual(self.app.state.timeout_counts["total"], 0)
        self.store.error = RedisTimeoutError("read timed out")
        with self.assertLogs("uvicorn.error", level="INFO") as records:
            await self.assert_fallback("redis_timeout")
        self.assertEqual(self.app.state.timeout_counts["redis_timeout"], 1)
        self.assertEqual(self.app.state.timeout_counts["total"], 1)
        self.assertTrue(any("fallback_reason=redis_timeout" in line and "timeout_count=1" in line for line in records.output))

    async def test_dependency_timeout_and_whole_request_deadline_are_counted_once(self):
        self.app.state.read_session_inputs = AsyncMock(side_effect=TimeoutError("dependency timed out"))
        await self.assert_fallback("dependency_timeout")
        cancelled = asyncio.Event()

        async def blocked(*args):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        self.app.state.read_session_inputs = blocked
        self.app.state.request_timeout = .03
        started = asyncio.get_running_loop().time()
        await self.assert_fallback("deadline")
        self.assertLess(asyncio.get_running_loop().time() - started, .25)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.app.state.timeout_counts, {
            "redis_timeout": 0, "dependency_timeout": 1, "deadline": 1, "redis_not_ready": 0, "total": 2,
        })

    async def test_django_clock_timeout_is_counted_before_popular_mode_or_bundle_check(self):
        count = 0
        for configured in (True, False):
            for popular in (True, False):
                with self.subTest(bundle=configured, popular=popular):
                    self.app.state.request_bundles = SimpleNamespace(pin=lambda: object()) if configured else None
                    payload = {
                        "replay_status": "clock_unavailable", "clock_failure_reason": "redis_timeout",
                        "popular_only": popular,
                    }
                    status, body = await call_recommendations(self.app, payload)
                    self.assertEqual(status, 200)
                    self.assertTrue(body["recommendations"])
                    self.assertIs(body["is_fallback"], True)
                    self.assertEqual(body["fallback_reason"], "redis_timeout")
                    count += 1
                    self.assertEqual(self.app.state.timeout_counts["redis_timeout"], count)
                    self.assertEqual(self.app.state.timeout_counts["total"], count)
        self.read.assert_not_awaited()
        self.neighbors.assert_not_awaited()
        self.app.state.rank_recommendations.assert_not_called()

    async def test_unclassified_clock_failure_and_missing_configuration_are_not_timeouts(self):
        for payload in (
            {"replay_status": "clock_unavailable"},
            {"replay_status": "clock_unavailable", "clock_failure_reason": None},
        ):
            status, body = await call_recommendations(self.app, payload)
            self.assertEqual(status, 200)
            self.assertEqual(body["fallback_reason"], "clock_unavailable")
        self.app.state.request_bundles = None
        status, body = await call_recommendations(self.app, {})
        self.assertEqual(status, 200)
        self.assertEqual(body["fallback_reason"], "bundle_unavailable")
        self.assertEqual(self.app.state.timeout_counts["total"], 0)
        self.assertEqual(self.app.state.timeout_counts["redis_timeout"], 0)

    async def test_clock_failure_reason_accepts_only_the_explicit_timeout_literal(self):
        for invalid in ("connection_refused", "deadline", "redis_not_ready", 1, {}):
            with self.subTest(value=invalid):
                status, _ = await call_recommendations(self.app, {
                    "replay_status": "clock_unavailable", "clock_failure_reason": invalid,
                })
                self.assertEqual(status, 422)
        self.assertEqual(self.app.state.timeout_counts["total"], 0)

    async def test_restart_during_feature_reads_or_ranking_discards_personalized_result(self):
        async def changed_during_read(*args):
            self.store.identity = "new-reader-process"
            self.store.marker = self.store.ready_marker("replay-205")
            return None, None, None

        self.read.side_effect = changed_during_read
        await self.assert_fallback("redis_not_ready")
        self.app.state.rank_recommendations.assert_not_called()
        self.read.side_effect = None

        def changed_during_rank(*args):
            self.store.identity = "new-ranking-process"
            self.store.marker = self.store.ready_marker("replay-205")
            return {"recommendations": ["1002"], "ranking_mode": "personalized"}

        self.app.state.rank_recommendations.side_effect = changed_during_rank
        await self.assert_fallback("redis_not_ready")
        self.assertEqual(self.app.state.timeout_counts["redis_not_ready"], 2)


class RedisReadDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_and_candidate_reads_share_remaining_request_budget(self):
        for kind in ("session", "candidate"):
            with self.subTest(kind=kind):
                stopped = asyncio.Event()

                async def blocked(*args, **kwargs):
                    try:
                        await asyncio.Event().wait()
                    finally:
                        stopped.set()

                loop = asyncio.get_running_loop()
                request = SimpleNamespace(
                    state=SimpleNamespace(started_at=loop.time() - .06),
                    app=SimpleNamespace(state=SimpleNamespace(
                        request_timeout=.09, online_stores={0: object()}, feature_definition_version="1",
                    )),
                )
                started = loop.time()
                if kind == "session":
                    with patch.object(online_session, "check_redis_recovery_ready", blocked):
                        with self.assertRaises(TimeoutError):
                            await online_session.read_session_inputs(request, {
                                "source": "replay", "user_id": "123", "replay_status": "replaying",
                                "replay_run_id": "replay-205", "replay_at": "2019-11-05T12:00:00Z",
                            }, None)
                else:
                    reader = CandidateInputs()
                    with patch.object(reader, "_read", blocked):
                        with self.assertRaises(TimeoutError):
                            await reader(request, None, {}, {})
                self.assertTrue(stopped.is_set())
                self.assertLess(loop.time() - started, .2)


class ScreenRecoveryGateTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        store = RecoveryStore()
        store.hmget = AsyncMock(return_value=["session-205", "replay-205:0:1", "0"])
        store.hgetall = AsyncMock(return_value={
            "session_id": "session-205", "processed_position": "replay-205:0:1",
            "last_accepted_at": "2019-11-05T12:00:00Z", "purchased": "0",
        })
        pool = MagicMock()
        request = SimpleNamespace(
            state=SimpleNamespace(request_id="screen-205", started_at=asyncio.get_running_loop().time()),
            app=SimpleNamespace(state=SimpleNamespace(online_stores={0: store}, conversion_pool=pool, request_timeout=.3)),
        )
        query = screen_state.CouponQuery(
            raw_session_id="web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47", pending=False,
            last_action_position={"run_id": "replay-205", "partition": 0, "offset": 1},
            replay_status="replaying", replay_run_id="replay-205", replay_at="2019-11-05T12:00:00Z",
            expected_session_id="session-205", expected_writer_run_id="replay-205",
        )
        return store, pool, request, query

    async def test_unverified_recovery_blocks_reflection_and_coupon_sql(self):
        store, pool, request, query = self.fixture()
        store.marker = {}
        reflection = await screen_state.screen_reflection(request, query)
        self.assertEqual(reflection["status"], "unavailable")
        self.assertIs(reflection["can_check_coupon"], False)
        coupon = await screen_state.screen_coupon(request, query)
        self.assertEqual(coupon["status"], "unavailable")
        self.assertIsNone(coupon["prediction_id"])
        pool.connection.assert_not_called()
        store.hgetall.assert_not_awaited()
        store.marker = store.ready_marker("replay-205")
        recovered = await screen_state._state(request, query)
        self.assertEqual(recovered["status"], "applied")
        self.assertIs(recovered["can_check_coupon"], True)

    async def test_restart_between_checks_cannot_authorize_coupon(self):
        store, pool, request, query = self.fixture()
        with patch.object(screen_state, "check_redis_recovery_ready", AsyncMock(side_effect=["before", "after"])):
            row = await screen_state._state(request, query)
        self.assertEqual(row["status"], "unavailable")
        self.assertIs(row["can_check_coupon"], False)
        pool.connection.assert_not_called()

    async def test_screen_deadline_cancels_a_stalled_feature_read(self):
        _, _, request, query = self.fixture()
        request.app.state.request_timeout = .03

        async def blocked(*args, **kwargs):
            await asyncio.Event().wait()

        with patch.object(screen_state, "check_redis_recovery_ready", blocked):
            row = await screen_state._state(request, query)
        self.assertEqual(row["status"], "unavailable")
        self.assertIs(row["can_check_coupon"], False)
