"""Permanent regression tests for #180 overload protection controls."""

import asyncio
import json
import os
import threading
import unittest
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import serving_tasks
from request_bundle import BundleVersion, RequestBundle


with patch.object(Path, "read_bytes", return_value=b"fixture-token"):
    import main as rec_main


def make_bundle(label="A"):
    version = BundleVersion(
        rec_model_version=f"rec-{label}",
        retriever_version=f"cf-{label}",
        ranker_version=f"ranker-{label}",
        feature_schema_version=1,
        policy_version="p1",
        bundle_key=f"rec/{label}/manifest.json",
        bundle_sha256="a" * 64,
    )
    return RequestBundle(version=version, assets={})


def popularity_row(product, rank, category="phones"):
    return dict(
        product_id=str(product),
        category_id="7",
        category_code=category,
        brand="handset",
        price=10.0,
        rank=rank,
        buyer_count=100 - rank,
    )


def build_popularity_objects(day, revision, *, run="run-a", overall=None, by_category=None):
    cutoff = f"2019-11-{day:02}T00:00:00Z"
    version = f"pop-201911{day:02}T000000Z-r{revision}"
    key = f"fallback/{run}/{version}/popular.json"
    document = dict(
        format_version=2,
        window_days=7,
        data_cutoff_utc=cutoff,
        generated_at_utc=cutoff,
        replay_run_id=run,
        list_version=version,
        publish_request_id="daily",
        overall=overall if overall is not None else [popularity_row(3, 1), popularity_row(4, 2)],
        by_category=by_category
        if by_category is not None
        else {"phones": [popularity_row(1, 1), popularity_row(2, 2), popularity_row(3, 3)]},
    )
    body = json.dumps(document).encode("utf-8")
    checksum = sha256(body).hexdigest()
    objects = {
        key: body,
        key + ".sha256": checksum.encode("ascii"),
        f"fallback/{run}/manifest.json": json.dumps(
            {
                "replay_run_id": run,
                "versions": [
                    {
                        "data_cutoff_utc": cutoff,
                        "list_version": version,
                        "sha256": checksum,
                        "key": key,
                    }
                ],
            }
        ).encode("utf-8"),
    }
    return version, objects


async def call_asgi(app, payload, *, request_id=None, disconnect_event=None):
    rid = request_id or str(uuid4())
    raw_body = json.dumps(payload).encode("utf-8")
    body_sent = False
    completed = asyncio.Event()
    response_status = None
    response_headers = {}
    chunks = []

    async def receive():
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        if disconnect_event is not None:
            await disconnect_event.wait()
            return {"type": "http.disconnect"}
        await completed.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal response_status
        if message["type"] == "http.response.start":
            response_status = message["status"]
            response_headers.update(
                {k.decode("latin1").lower(): v.decode("latin1") for k, v in message.get("headers", ())}
            )
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                completed.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/internal/recommendations",
        "raw_path": b"/internal/recommendations",
        "query_string": b"",
        "headers": [
            (b"authorization", b"Bearer fixture-token"),
            (b"content-type", b"application/json"),
            (b"x-request-id", rid.encode("ascii")),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
    }
    await app(scope, receive, send)
    completed.set()
    raw = b"".join(chunks)
    parsed = json.loads(raw) if raw else None
    return response_status, response_headers, parsed, scope.get("state", {})


def personalized_result(bundle, snapshot, rows):
    return {
        "rec_model_version": bundle.version.rec_model_version,
        "retriever_version": bundle.version.retriever_version,
        "ranking_mode": "hybrid",
        "candidate_count": 100,
        "recommendations": [str(1000 + i) for i in range(10)],
    }


class OverloadProtectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(rec_main, "internal_token", b"fixture-token"))
        self.bundle = make_bundle("A")

    def build_app(self, *, read_session, rank_fn, read_neighbors=None, env=None):
        registry = SimpleNamespace(pin=lambda: self.bundle)

        @asynccontextmanager
        async def lifespan(app):
            app.state.request_bundles = registry
            app.state.relation_pool = object()
            app.state.read_session_inputs = read_session
            app.state.interest_item_ids = lambda snapshot: snapshot["interests"]
            app.state.rank_recommendations = rank_fn
            yield

        patch_env = {
            "REC_REQUEST_TIMEOUT_S": "10.0",
            "REC_RANK_CONCURRENCY": "1",
            "REC_MIN_RANK_BUDGET_S": "0",
            "REC_MAX_PERSONALIZED_INFLIGHT": "0",
        }
        if env:
            patch_env.update(env)
        neighbors_mock = read_neighbors or AsyncMock(return_value={10: [(11, 0.9)]})
        return rec_main.create_app(lifespan), neighbors_mock, patch_env

    async def test_pod_budget_shared_by_routes_includes_response_send_and_recovers(self):
        entered, release, sending, finish = (asyncio.Event() for _ in range(4))

        async def read(request, payload, bundle):
            entered.set()
            await release.wait()
            return {"interests": [10]}

        app, neighbors, env = self.build_app(
            read_session=read, rank_fn=personalized_result,
            env={"WEB_CONCURRENCY": "2", "REC_MAX_RECOMMENDATIONS_PER_POD": "5",
                 "REC_MAX_PERSONALIZED_INFLIGHT": "1"},
        )

        async def slow_send(scope, receive, send):
            async def hold(message):
                if message["type"] == "http.response.body":
                    sending.set()
                    await finish.wait()
                await send(message)
            await app(scope, receive, hold)

        async def detail(scope, receive, send):
            scope["path"] += "/detail"
            async def unread():
                self.fail("Rejected requests must not read the body")
            await app(scope, unread, send)

        with patch.dict(os.environ, env), patch.object(rec_main, "read_neighbors_async", neighbors):
            async with app.router.lifespan_context(app), asyncio.timeout(4):
                first = asyncio.create_task(call_asgi(app, {}))
                await entered.wait()
                second = asyncio.create_task(call_asgi(slow_send, {}))
                await sending.wait()
                try:
                    rid = str(uuid4())
                    with patch.object(rec_main, "_fallback", side_effect=AssertionError):
                        code, headers, _, state = await call_asgi(detail, {}, request_id=rid)
                        self.assertEqual((code, headers["x-request-id"], headers["retry-after"]), (503, rid, "1"))
                        self.assertEqual(state["ranking_mode"], "rejected")
                        self.assertEqual((await call_asgi(app, {}, request_id="bad"))[0], 422)
                        with patch.object(rec_main, "internal_token", b"other"):
                            self.assertEqual((await call_asgi(app, {}))[0], 401)
                    neighbors.assert_not_awaited()
                    metrics = app.state.serving_metrics.registry
                    self.assertEqual(metrics.get_sample_value("rec_api_recommendation_rejections_total"), 1)
                finally:
                    release.set()
                    finish.set()
                    normal, fallback = await asyncio.gather(first, second)
                self.assertEqual(normal[2]["status"], "ok")
                self.assertEqual(fallback[2]["fallback_reason"], "overloaded")
                self.assertEqual((await call_asgi(app, {}))[2]["status"], "ok")

    async def test_full_budget_released_on_cancellation_send_error_and_timeout(self):
        app, _, env = self.build_app(
            read_session=AsyncMock(), rank_fn=personalized_result,
            env={"WEB_CONCURRENCY": "1", "REC_MAX_RECOMMENDATIONS_PER_POD": "2",
                 "REC_MAX_PERSONALIZED_INFLIGHT": "1"},
        )
        blocked = asyncio.Event()

        async def stalled(scope, receive, send):
            async def wait():
                blocked.set()
                await asyncio.Event().wait()
            await app(scope, wait, send)

        async def broken(scope, receive, send):
            async def fail(message):
                raise ConnectionResetError
            await app(scope, receive, fail)

        async def stalled_send(scope, receive, send):
            async def block(message):
                if message["type"] == "http.response.body":
                    await asyncio.Event().wait()
                await send(message)
            await app(scope, receive, block)

        with patch.dict(os.environ, env):
            async with app.router.lifespan_context(app), asyncio.timeout(3):
                slots = app.state.recommendation_slots
                async with slots:
                    pending = asyncio.create_task(call_asgi(stalled, {}))
                    await blocked.wait()
                    self.assertTrue(slots.locked())
                    pending.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await pending
                    with self.assertRaises(ConnectionResetError):
                        await call_asgi(broken, {"popular_only": True})
                    app.state.request_timeout = .05
                    self.assertEqual((await call_asgi(stalled, {}))[2]["fallback_reason"], "deadline")
                    with self.assertRaises(TimeoutError):
                        await call_asgi(stalled_send, {"popular_only": True})
                    self.assertEqual((await call_asgi(app, {"popular_only": True}))[0], 200)
                    self.assertFalse(slots.locked())

    async def test_invalid_worker_or_pod_capacity_fails_at_startup(self):
        for workers, budget in (("0", "12"), ("2", "0"), ("2", "11")):
            app, _, env = self.build_app(
                read_session=AsyncMock(), rank_fn=personalized_result,
                env={"WEB_CONCURRENCY": workers, "REC_MAX_RECOMMENDATIONS_PER_POD": budget,
                     "REC_MAX_PERSONALIZED_INFLIGHT": "5"},
            )
            with self.subTest(workers=workers, budget=budget), patch.dict(os.environ, env):
                with self.assertRaisesRegex(ValueError, "REC_MAX_RECOMMENDATIONS_PER_POD"):
                    async with app.router.lifespan_context(app):
                        self.fail("Invalid budget accepted")

    # --- 1. 최소 기한 2건 ---

    async def test_min_rank_budget_below_25ms_skips_model_and_records_no_rank_span(self):
        real_loop = asyncio.get_running_loop()
        for phase in ("before_slot", "inside_worker"):
            with self.subTest(phase=phase):
                rank_mock = MagicMock(side_effect=personalized_result)
                fake_time = [None]
                fake_mono = [1000.0]

                class ClockLoopProxy:
                    def time(self):
                        return real_loop.time() if fake_time[0] is None else fake_time[0]

                    def __getattr__(self, name):
                        return getattr(real_loop, name)

                async def read_session(request, payload, bundle):
                    deadline = request.state.started_at + request.app.state.request_timeout
                    if phase == "before_slot":
                        # 24ms remaining when _acquire_slot checks deadline - min_rank_budget
                        fake_time[0] = deadline - 0.024
                    else:
                        # 25ms at _acquire_slot, then 24ms when invoke() checks monotonic()
                        fake_time[0] = deadline - 0.025
                    return {"interests": [10]}

                mono_calls = [0]

                def controlled_monotonic():
                    mono_calls[0] += 1
                    if phase == "inside_worker" and mono_calls[0] >= 2:
                        return fake_mono[0] + 0.001
                    return fake_mono[0]

                app, neighbors_mock, env = self.build_app(
                    read_session=read_session,
                    rank_fn=rank_mock,
                    env={"REC_MIN_RANK_BUDGET_S": "0.025"},
                )
                with patch.dict(os.environ, env, clear=False), \
                     patch.object(rec_main, "read_neighbors_async", neighbors_mock), \
                     patch.object(serving_tasks.asyncio, "get_running_loop", return_value=ClockLoopProxy()), \
                     patch.object(serving_tasks, "monotonic", side_effect=controlled_monotonic):
                    async with app.router.lifespan_context(app):
                        with self.assertLogs("uvicorn.error", level="INFO") as logs:
                            status, _, body, state = await call_asgi(app, {"session_id": "s-24ms"})

                self.assertEqual(status, 200)
                self.assertEqual(body["status"], "fallback")
                self.assertIs(body["is_fallback"], True)
                self.assertEqual(len(body["recommendations"]), 10)
                self.assertEqual(rank_mock.call_count, 0)
                self.assertEqual(state.get("fallback_reason"), "rank_budget")
                self.assertNotIn("rank_start_ns", state)
                self.assertNotIn("rank_end_ns", state)
                self.assertTrue(
                    any("status=200 result=fallback reason=rank_budget" in line for line in logs.output),
                    logs.output,
                )

    async def test_min_rank_budget_at_25ms_and_26ms_invokes_model_once(self):
        real_loop = asyncio.get_running_loop()
        for remaining_s in (0.025, 0.026):
            with self.subTest(remaining_ms=int(remaining_s * 1000)):
                rank_mock = MagicMock(side_effect=personalized_result)
                fake_time = [None]

                class ClockLoopProxy:
                    def time(self):
                        return real_loop.time() if fake_time[0] is None else fake_time[0]

                    def __getattr__(self, name):
                        return getattr(real_loop, name)

                async def read_session(request, payload, bundle):
                    deadline = request.state.started_at + request.app.state.request_timeout
                    fake_time[0] = deadline - remaining_s
                    return {"interests": [10]}

                app, neighbors_mock, env = self.build_app(
                    read_session=read_session,
                    rank_fn=rank_mock,
                    env={"REC_MIN_RANK_BUDGET_S": "0.025"},
                )
                with patch.dict(os.environ, env, clear=False), \
                     patch.object(rec_main, "read_neighbors_async", neighbors_mock), \
                     patch.object(serving_tasks.asyncio, "get_running_loop", return_value=ClockLoopProxy()), \
                     patch.object(serving_tasks, "monotonic", return_value=1000.0):
                    async with app.router.lifespan_context(app):
                        status, _, body, state = await call_asgi(app, {"session_id": "s-ok"})

                self.assertEqual(status, 200)
                self.assertEqual(body["status"], "ok")
                self.assertIs(body["is_fallback"], False)
                self.assertEqual(len(body["recommendations"]), 10)
                self.assertEqual(rank_mock.call_count, 1)
                self.assertIn("rank_start_ns", state)
                self.assertIn("rank_end_ns", state)

    # --- 2. 연결 종료 2건 ---

    async def test_disconnect_during_redis_or_sql_returns_499_and_releases_admission(self):
        for wait_stage in ("redis", "sql"):
            with self.subTest(wait_stage=wait_stage):
                entered = asyncio.Event()
                blocker = asyncio.Event()
                rank_mock = MagicMock(side_effect=personalized_result)

                async def read_session(request, payload, bundle):
                    if payload.get("hold") and wait_stage == "redis":
                        entered.set()
                        await blocker.wait()
                    return {"interests": [10]}

                async def read_neighbors(pool, bundle, ids, request_id):
                    if wait_stage == "sql" and not entered.is_set():
                        entered.set()
                        await blocker.wait()
                    return {10: [(11, 0.9)]}

                app, _, env = self.build_app(
                    read_session=read_session,
                    rank_fn=rank_mock,
                    read_neighbors=AsyncMock(side_effect=read_neighbors),
                    env={"REC_MAX_PERSONALIZED_INFLIGHT": "1"},
                )
                with patch.dict(os.environ, env, clear=False), \
                     patch.object(rec_main, "read_neighbors_async", side_effect=read_neighbors):
                    async with app.router.lifespan_context(app):
                        disconnect = asyncio.Event()
                        first = asyncio.create_task(
                            call_asgi(app, {"session_id": "s1", "hold": True}, disconnect_event=disconnect)
                        )
                        await asyncio.wait_for(entered.wait(), timeout=2)
                        self.assertEqual(app.state.rank_executor._admitted, 1)

                        disconnect.set()
                        status1, _, _, state1 = await asyncio.wait_for(first, timeout=2)
                        self.assertEqual(status1, 499)
                        self.assertEqual(state1.get("result_reason"), "client_disconnected")
                        self.assertEqual(rank_mock.call_count, 0)
                        self.assertEqual(app.state.rank_executor._admitted, 0)

                        # Admission slot must be released so the next request gets personalized 200.
                        status2, _, body2, _ = await call_asgi(app, {"session_id": "s2"})
                        self.assertEqual(status2, 200)
                        self.assertEqual(body2["status"], "ok")
                        self.assertIs(body2["is_fallback"], False)
                        self.assertEqual(rank_mock.call_count, 1)

    async def test_disconnect_during_native_rank_holds_admission_and_slot_until_completion(self):
        native_started = threading.Event()
        release_native = threading.Event()
        rank_calls = []

        def blocking_rank(bundle, snapshot, rows):
            rank_calls.append(snapshot["sid"])
            if snapshot["sid"] == "s1":
                native_started.set()
                release_native.wait(timeout=5)
            return personalized_result(bundle, snapshot, rows)

        async def read_session(request, payload, bundle):
            return {"sid": payload["session_id"], "interests": [10]}

        app, neighbors_mock, env = self.build_app(
            read_session=read_session,
            rank_fn=blocking_rank,
            env={"REC_RANK_CONCURRENCY": "1", "REC_MAX_PERSONALIZED_INFLIGHT": "1"},
        )
        with patch.dict(os.environ, env, clear=False), \
             patch.object(rec_main, "read_neighbors_async", neighbors_mock):
            async with app.router.lifespan_context(app):
                disconnect = asyncio.Event()
                first = asyncio.create_task(
                    call_asgi(app, {"session_id": "s1"}, disconnect_event=disconnect)
                )
                await asyncio.to_thread(native_started.wait, 2)
                disconnect.set()
                status1, _, _, state1 = await asyncio.wait_for(first, timeout=2)
                self.assertEqual(status1, 499)
                self.assertEqual(state1.get("result_reason"), "client_disconnected")

                # Native job is still running: admission and slot must stay held.
                self.assertEqual(app.state.rank_executor._admitted, 1)
                status2, _, body2, state2 = await call_asgi(app, {"session_id": "s2"})
                self.assertEqual(status2, 200)
                self.assertEqual(body2["status"], "fallback")
                self.assertIs(body2["is_fallback"], True)
                self.assertEqual(state2.get("fallback_reason"), "overloaded")
                self.assertEqual(rank_calls, ["s1"])

                # Release the native job and wait for the done callback to free the permit & slot.
                release_native.set()
                for _ in range(100):
                    if app.state.rank_executor._admitted == 0:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(app.state.rank_executor._admitted, 0)

                status3, _, body3, _ = await call_asgi(app, {"session_id": "s3"})
                self.assertEqual(status3, 200)
                self.assertEqual(body3["status"], "ok")
                self.assertIs(body3["is_fallback"], False)
                self.assertEqual(rank_calls, ["s1", "s3"])

    # --- 3. 조기 대체 3건 ---

    async def test_sixth_concurrent_request_skips_redis_sql_and_rank(self):
        entered_count = 0
        five_entered = asyncio.Event()
        release_five = asyncio.Event()
        redis_calls = 0
        sql_calls = 0
        rank_mock = MagicMock(side_effect=personalized_result)

        async def read_session(request, payload, bundle):
            nonlocal entered_count, redis_calls
            redis_calls += 1
            entered_count += 1
            if entered_count == 5:
                five_entered.set()
            await release_five.wait()
            return {"interests": [10]}

        async def read_neighbors(pool, bundle, ids, request_id):
            nonlocal sql_calls
            sql_calls += 1
            return {10: [(11, 0.9)]}

        app, _, env = self.build_app(
            read_session=read_session,
            rank_fn=rank_mock,
            env={"REC_MAX_PERSONALIZED_INFLIGHT": "5"},
        )
        with patch.dict(os.environ, env, clear=False), \
             patch.object(rec_main, "read_neighbors_async", side_effect=read_neighbors):
            async with app.router.lifespan_context(app):
                inflight = [
                    asyncio.create_task(call_asgi(app, {"session_id": f"s-{i}"}))
                    for i in range(5)
                ]
                await asyncio.wait_for(five_entered.wait(), timeout=2)
                self.assertEqual(redis_calls, 5)
                self.assertEqual(sql_calls, 0)
                self.assertEqual(rank_mock.call_count, 0)

                with self.assertLogs("uvicorn.error", level="INFO") as logs:
                    status6, _, body6, state6 = await call_asgi(app, {"session_id": "s-6"})

                self.assertEqual(status6, 200)
                self.assertEqual(body6["status"], "fallback")
                self.assertIs(body6["is_fallback"], True)
                self.assertEqual(len(body6["recommendations"]), 10)
                self.assertEqual(state6.get("fallback_reason"), "overloaded")
                # 6th request must not touch Redis, SQL, or rank.
                self.assertEqual(redis_calls, 5)
                self.assertEqual(sql_calls, 0)
                self.assertEqual(rank_mock.call_count, 0)
                self.assertTrue(
                    any("status=200 result=fallback reason=overloaded" in line for line in logs.output),
                    logs.output,
                )

                release_five.set()
                results = await asyncio.gather(*inflight)
                self.assertTrue(all(st == 200 and b["status"] == "ok" for st, _, b, _ in results))
                self.assertEqual(app.state.rank_executor._admitted, 0)

    async def test_pre_redis_fallback_applies_detail_exclusions_category_and_replay_clock(self):
        entered_count = 0
        five_entered = asyncio.Event()
        release_five = asyncio.Event()
        redis_calls = 0
        rank_mock = MagicMock(side_effect=personalized_result)

        async def read_session(request, payload, bundle):
            nonlocal entered_count, redis_calls
            redis_calls += 1
            entered_count += 1
            if entered_count == 5:
                five_entered.set()
            await release_five.wait()
            return {"interests": [10]}

        day2_version, objects = build_popularity_objects(2, 1, run="run-a")
        app, neighbors_mock, env = self.build_app(
            read_session=read_session,
            rank_fn=rank_mock,
            env={"REC_MAX_PERSONALIZED_INFLIGHT": "5"},
        )
        with patch.dict(os.environ, env, clear=False), \
             patch.object(rec_main, "read_neighbors_async", neighbors_mock):
            async with app.router.lifespan_context(app):
                base_version = app.state.fallback.recommend("init")["rec_model_version"]
                self.assertTrue(
                    app.state.fallback.refresh(objects.__getitem__, "run-a", "2019-11-02T12:00:00Z")
                )

                inflight = [
                    asyncio.create_task(call_asgi(app, {"session_id": f"s-{i}"}))
                    for i in range(5)
                ]
                await asyncio.wait_for(five_entered.wait(), timeout=2)

                # Matching replay run & cutoff: exclude current(1) & excluded(2), category phones(3) + overall(4).
                status, _, body, state = await call_asgi(
                    app,
                    {
                        "category_key": "phones",
                        "current_product_id": 1,
                        "excluded_ids": [2],
                        "limit": 3,
                        "replay_status": "replaying",
                        "replay_run_id": "run-a",
                        "replay_at": "2019-11-02T14:00:00Z",
                    },
                )
                self.assertEqual(status, 200)
                self.assertEqual(body["status"], "fallback")
                self.assertIs(body["is_fallback"], True)
                self.assertEqual(state.get("fallback_reason"), "overloaded")
                self.assertEqual(body["rec_model_version"], day2_version)
                self.assertEqual(body["recommendations"], ["3", "4"])
                self.assertEqual(redis_calls, 5)
                self.assertEqual(neighbors_mock.await_count, 0)
                self.assertEqual(rank_mock.call_count, 0)

                # Earlier replay time or mismatched run must not use day-2 list; falls back to base.
                for run_id, replay_at in (("run-a", "2019-11-01T12:00:00Z"), ("run-b", "2019-11-02T14:00:00Z")):
                    with self.subTest(run_id=run_id, replay_at=replay_at):
                        st, _, b, _ = await call_asgi(
                            app,
                            {
                                "replay_status": "replaying",
                                "replay_run_id": run_id,
                                "replay_at": replay_at,
                            },
                        )
                        self.assertEqual(st, 200)
                        self.assertEqual(b["status"], "fallback")
                        self.assertEqual(b["rec_model_version"], base_version)

                release_five.set()
                await asyncio.gather(*inflight)

    async def test_pre_redis_fallback_clock_only_payload_returns_eligible_overall(self):
        entered_count = 0
        five_entered = asyncio.Event()
        release_five = asyncio.Event()
        redis_calls = 0
        rank_mock = MagicMock(side_effect=personalized_result)

        async def read_session(request, payload, bundle):
            nonlocal entered_count, redis_calls
            redis_calls += 1
            entered_count += 1
            if entered_count == 5:
                five_entered.set()
            await release_five.wait()
            return {"interests": [10]}

        day2_version, objects = build_popularity_objects(2, 1, run="run-a")
        app, neighbors_mock, env = self.build_app(
            read_session=read_session,
            rank_fn=rank_mock,
            env={"REC_MAX_PERSONALIZED_INFLIGHT": "5"},
        )
        with patch.dict(os.environ, env, clear=False), \
             patch.object(rec_main, "read_neighbors_async", neighbors_mock):
            async with app.router.lifespan_context(app):
                base_version = app.state.fallback.recommend("init")["rec_model_version"]
                self.assertTrue(
                    app.state.fallback.refresh(objects.__getitem__, "run-a", "2019-11-02T12:00:00Z")
                )

                inflight = [
                    asyncio.create_task(call_asgi(app, {"session_id": f"s-{i}"}))
                    for i in range(5)
                ]
                await asyncio.wait_for(five_entered.wait(), timeout=2)

                # Clock-only payload (no current_product_id / excluded_ids / category_key):
                # 1) Base cutoff returns 10 items from image base without assuming unseen exclusions.
                st_base, _, body_base, state_base = await call_asgi(
                    app,
                    {
                        "replay_status": "replaying",
                        "replay_run_id": "run-a",
                        "replay_at": "2019-11-01T12:00:00Z",
                    },
                )
                self.assertEqual(st_base, 200)
                self.assertEqual(body_base["status"], "fallback")
                self.assertIs(body_base["is_fallback"], True)
                self.assertEqual(state_base.get("fallback_reason"), "overloaded")
                self.assertEqual(body_base["rec_model_version"], base_version)
                self.assertEqual(len(body_base["recommendations"]), 10)

                # 2) Eligible day-2 list with 2 overall rows returns those 2 items cleanly.
                st_day2, _, body_day2, state_day2 = await call_asgi(
                    app,
                    {
                        "replay_status": "replaying",
                        "replay_run_id": "run-a",
                        "replay_at": "2019-11-02T12:00:00Z",
                    },
                )
                self.assertEqual(st_day2, 200)
                self.assertEqual(body_day2["status"], "fallback")
                self.assertIs(body_day2["is_fallback"], True)
                self.assertEqual(state_day2.get("fallback_reason"), "overloaded")
                self.assertEqual(body_day2["rec_model_version"], day2_version)
                self.assertEqual(body_day2["recommendations"], ["3", "4"])
                self.assertEqual(redis_calls, 5)
                self.assertEqual(neighbors_mock.await_count, 0)
                self.assertEqual(rank_mock.call_count, 0)

                release_five.set()
                await asyncio.gather(*inflight)

    async def test_personalized_and_fallback_expose_feedback_feature_fields(self):
        revisions = {"2019-11-03": {"run_id": "run-a", "revision": 4}}

        async def read_inputs(_request, _payload, _bundle):
            return {
                "interests": [1001],
                "session_id": "sess-1",
                "processed_position": {"run_id": "run-a", "partition": 0, "offset": 4},
                "excluded_ids": [],
                "category_key": None,
                "current_product_id": None,
                "replay_status": "replaying",
                "replay_run_id": "run-a",
                "replay_at": "2019-11-03T14:20:11Z",
            }

        def fake_rank(_bundle, _snapshot, _rows):
            return {
                "items": [{"item_id": "1001", "rank": 1}],
                "recommendations": ["1001"],
                "ranking_mode": "hybrid",
                "rec_model_version": "rec-F",
                "feature_revision": "run-a:0:4",
                "feature_as_of_at": "2019-11-03T00:00:00Z",
                "feature_read_at": "2019-11-03T14:20:11.386000+00:00",
                "interest_day_revisions": revisions,
                "interest7d_as_of_at": "2019-11-03T00:00:00Z",
            }

        app, neighbors_mock, env = self.build_app(read_session=read_inputs, rank_fn=fake_rank)
        with patch.dict(os.environ, env, clear=False), \
             patch.object(rec_main, "read_neighbors_async", neighbors_mock):
            async with app.router.lifespan_context(app):
                st_ok, _, body_ok, _ = await call_asgi(app, {"raw_session_id": "web-1"})
                self.assertEqual(st_ok, 200)
                self.assertEqual(body_ok["feature_read_at"], "2019-11-03T14:20:11.386000+00:00")
                self.assertEqual(body_ok["interest_day_revisions"], revisions)
                self.assertEqual(body_ok["interest7d_as_of_at"], "2019-11-03T00:00:00Z")

                st_fb, _, body_fb, _ = await call_asgi(app, {"popular_only": True})
                self.assertEqual(st_fb, 200)
                self.assertIs(body_fb["is_fallback"], True)
                self.assertIsNone(body_fb["feature_read_at"])
                self.assertIsNone(body_fb["interest_day_revisions"])
                self.assertIsNone(body_fb["interest7d_as_of_at"])


if __name__ == "__main__":
    unittest.main()
