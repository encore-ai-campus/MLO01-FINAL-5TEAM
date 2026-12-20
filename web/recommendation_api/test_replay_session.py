"""Regression tests for replay recommendation requests in #185."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import online_session
from request_bundle import BundleVersion, RequestBundle
from serving_tasks import PersonalizationSkipped


with patch.object(Path, "read_bytes", return_value=b"fixture-token"):
    import main as rec_main


class _FakeAsyncPipeline:
    def __init__(self, responses):
        self.responses = list(responses)
        self.commands = []
        self.watched = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def watch(self, *keys):
        self.watched.extend(keys)

    def multi(self):
        self.commands.append(("multi",))

    def hgetall(self, key):
        self.commands.append(("hgetall", key))
        return self

    def lrange(self, key, start, stop):
        self.commands.append(("lrange", key, start, stop))
        return self

    def hmget(self, key, *fields):
        self.commands.append(("hmget", key, *fields))
        return self

    def get(self, key):
        self.commands.append(("get", key))
        return self

    def hget(self, key, field):
        self.commands.append(("hget", key, field))
        return self

    async def execute(self):
        return self.responses


def _make_bundle():
    version = BundleVersion(
        rec_model_version="rec-replay-test",
        retriever_version="cf-replay-test",
        ranker_version="ranker-replay-test",
        feature_schema_version=1,
        policy_version="p1",
        bundle_key="rec/test/manifest.json",
        bundle_sha256="b" * 64,
    )
    return RequestBundle(version=version, assets={})


async def _call_asgi(app, payload, *, token="fixture-token"):
    rid = str(uuid4())
    raw_body = json.dumps(payload).encode("utf-8")
    body_sent = False
    completed = asyncio.Event()
    response_status = None
    chunks = []

    async def receive():
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        await completed.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal response_status
        if message["type"] == "http.response.start":
            response_status = message["status"]
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                completed.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "path": "/internal/recommendations",
        "raw_path": b"/internal/recommendations",
        "query_string": b"",
        "headers": [
            (b"authorization", f"Bearer {token}".encode("ascii")),
            (b"content-type", b"application/json"),
            (b"x-request-id", rid.encode("ascii")),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
        "scheme": "http",
    }
    await app(scope, receive, send)
    return response_status, json.loads(b"".join(chunks).decode("utf-8"))


class ReplayOnlineSessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(
            online_session, "check_redis_recovery_ready", AsyncMock(return_value="redis-test"),
        ))

    def _replay_store(self, *, user_id="512345949", anchor_user="512345949", pos_offset=10, rev_offset=10,
                      day_offset="10", ack_offset=None):
        at = "2019-11-05T12:00:00Z"
        session_id = "2019-Nov.csv.gz:100"
        pos_str = f"run-rpl:0:{pos_offset}"
        rev_str = f"run-rpl:0:{rev_offset}"
        event = {
            "event_id": session_id,
            "product_id": "1004856",
            "event_type": "view",
            "occurred_at": at,
            "event_seq": 100,
            "source": "2019-Nov.csv.gz",
            "user_id": anchor_user,
            "session_id": session_id,
        }
        session_row = {
            "features": json.dumps({
                "session_start_event_id": session_id,
                "last_event_id": session_id,
                "event_count": 1,
            }),
            "as_of": at,
            "available_at": at,
            "feature_revision": rev_str,
        }
        bought_row = {
            "items": json.dumps({"7001": "2019-11-04T09:00:00Z"}),
            "last_positions": json.dumps({"0": pos_str}),
        }
        recent_interest = [
            json.dumps([{"product_id": "1004741", "views": 2, "carted": False,
                         "event_time_utc": "2019-11-04T00:00:00Z"}]),
            "2019-11-04T00:00:00Z",
            "2019-11-04T00:01:00Z",
            "gen-1",
        ]
        user_batch = {
            "features": json.dumps({"views_30d": 12, "purchases_30d": 1}),
            "as_of": "2019-11-05T00:00:00Z",
            "available_at": "2019-11-05T00:01:00Z",
        }
        day_curr = (
            json.dumps({"products": {"1004856": {session_id: {
                "views": 1, "carted": False, "event_type": "view",
                "event_time_utc": at, "order": [at, 0, str(pos_offset)],
            }}}}),
            "3",
            "run-rpl",
        )
        read_pipe = _FakeAsyncPipeline([
            session_row, ["1004856"], [json.dumps(event)],
            bought_row, recent_interest, [None] * 4, None, user_batch, (None, None, None), day_curr,
        ])
        guard_pipe = _FakeAsyncPipeline([[session_id, pos_str, at], day_offset])
        if anchor_user != user_id:
            second_read_pipe = _FakeAsyncPipeline([
                session_row, ["1004856"], [json.dumps(event)],
                bought_row, recent_interest, [None] * 4, None, user_batch, (None, None, None), day_curr,
            ])
            pipes = [_FakeAsyncPipeline([]), read_pipe, guard_pipe, second_read_pipe]
        else:
            pipes = [guard_pipe, read_pipe]

        store = MagicMock()
        store.connection_pool.connection_kwargs = {"db": 0}
        store.pipeline.side_effect = pipes
        store.hgetall = AsyncMock(return_value={
            "session_id": session_id,
            "processed_position": pos_str,
            "last_accepted_at": at,
            "purchased": "0",
        })
        request = SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(
            online_stores={0: store},
            feature_definition_version="1",
        )))
        payload = {
            "source": "replay",
            "user_id": user_id,
            "replay_status": "replaying",
            "replay_run_id": "run-rpl",
            "replay_at": at,
            "page": "detail",
            "current_product_id": 1004856,
        }
        if ack_offset is not None:
            payload["last_action_position"] = {"run_id": "run-rpl", "partition": 0, "offset": ack_offset}
        return request, payload, store, guard_pipe, read_pipe

    async def test_replay_reads_user_key_skips_browser_purchases_and_preserves_metadata(self):
        request, payload, store, guard_pipe, read_pipe = self._replay_store(ack_offset=10)
        snapshot = await online_session.read_session_inputs(request, payload, None)

        store.hgetall.assert_awaited_once_with("rec:feat:current_session:512345949")
        self.assertFalse(any("rec:feat:browser:" in key for key in guard_pipe.watched))
        self.assertFalse(any("rec:feat:browser:" in str(cmd) for cmd in read_pipe.commands))
        self.assertEqual(snapshot["browser_purchases"], [])
        self.assertEqual(snapshot["user_purchases"], [7001])
        self.assertEqual(snapshot["excluded_ids"], [7001])
        self.assertEqual(snapshot["feature_revision"], "run-rpl:0:10")
        self.assertEqual(snapshot["recent_interest"]["as_of"], "2019-11-04T00:00:00Z")
        self.assertEqual(snapshot["user_batch"]["as_of"], "2019-11-05T00:00:00Z")
        self.assertEqual(snapshot["today_interest"]["revisions"], {"2019-11-05": {"run_id": "run-rpl", "revision": 3}})
        self.assertIsInstance(snapshot["raw_session_id"], str)
        self.assertEqual(snapshot["raw_session_id"], "")

    async def test_watches_days_before_feature_read_and_parses_each_snapshot_once(self):
        request, payload, _, guard, _ = self._replay_store()
        watch = AsyncMock(wraps=guard.watch)
        guard.watch = watch
        read = online_session.read_session_features

        async def checked(*args, **kwargs):
            watch.assert_awaited_once()
            self.assertIn('rec:feat:user:512345949:interest_day:2019-11-04', guard.watched)
            self.assertIn('rec:feat:user:512345949:interest_day:2019-11-05', guard.watched)
            return await read(*args, **kwargs)

        with patch.object(online_session, 'read_session_features', checked), patch.object(
            online_session, 'parse_session_events', wraps=online_session.parse_session_events
        ) as parse:
            await online_session.read_session_inputs(request, payload, None)
        watch.assert_awaited_once()
        parse.assert_called_once()

    async def test_replay_omitted_last_action_position_uses_processed_position(self):
        request, payload, _, _, _ = self._replay_store(ack_offset=None)
        snapshot = await online_session.read_session_inputs(request, payload, None)
        self.assertEqual(snapshot["session_id"], "2019-Nov.csv.gz:100")
        self.assertEqual(snapshot["feature_revision"], "run-rpl:0:10")

    async def test_replay_rejects_invalid_clock_user_pending_ack_revision_and_user_mismatch(self):
        cases = (
            ({"replay_status": "no_replay", "replay_run_id": None}, "clock_unavailable"),
            ({"user_id": None}, "no_session"),
            ({"user_id": "web-7"}, "no_session"),
            ({"pending": True}, "action_pending"),
            ({"last_action_position": {"run_id": "run-rpl", "partition": 0, "offset": 11}}, "action_not_applied"),
        )
        for overrides, expected_reason in cases:
            with self.subTest(overrides=overrides):
                request, payload, _, _, _ = self._replay_store(ack_offset=10)
                payload.update(overrides)
                with self.assertRaises(PersonalizationSkipped) as exc:
                    await online_session.read_session_inputs(request, payload, None)
                self.assertEqual(exc.exception.reason, expected_reason)

        request_rev, payload_rev, _, _, _ = self._replay_store(pos_offset=10, rev_offset=11, ack_offset=10)
        with self.assertRaises(PersonalizationSkipped) as exc_rev:
            await online_session.read_session_inputs(request_rev, payload_rev, None)
        self.assertEqual(exc_rev.exception.reason, "session_changed")

        request_user, payload_user, _, _, _ = self._replay_store(user_id="512345949", anchor_user="999", ack_offset=10)
        with self.assertRaises(PersonalizationSkipped) as exc_user:
            await online_session.read_session_inputs(request_user, payload_user, None)
        self.assertEqual(exc_user.exception.reason, "session_changed")

    async def test_web_request_still_requires_raw_session_pending_and_last_action_position(self):
        request = SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(
            online_stores={0: MagicMock()}, feature_definition_version="1",
        )))
        base = {
            "replay_status": "replaying",
            "replay_run_id": "run-web",
            "replay_at": "2019-11-05T12:00:00Z",
            "raw_session_id": "web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
            "pending": False,
            "last_action_position": {"run_id": "run-web", "partition": 0, "offset": 2},
        }
        for missing, expected in (
            ({"raw_session_id": None}, "no_session"),
            ({"pending": None}, "action_pending"),
            ({"last_action_position": None}, "action_not_applied"),
        ):
            with self.subTest(missing=missing):
                payload = {**base, **missing}
                with self.assertRaises(PersonalizationSkipped) as exc:
                    await online_session.read_session_inputs(request, payload, None)
                self.assertEqual(exc.exception.reason, expected)


class ReplayRecommendationRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(rec_main, "internal_token", b"fixture-token"))
        @asynccontextmanager
        async def offline(app):
            yield

        with patch.object(Path, "read_bytes", return_value=b"fixture-token"):
            self.app = rec_main.create_app(lifespan=offline)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))

    async def test_replay_personalized_returns_feature_record_and_omits_screen_fields(self):
        bundle = _make_bundle()
        feature_record = {
            "feature_revision": "run-rpl:0:10",
            "feature_read_at": "2019-11-05T12:00:00+00:00",
            "session": {"as_of": "2019-11-05T12:00:00Z", "available_at": "2019-11-05T12:00:00Z"},
            "processed_position": {"run_id": "run-rpl", "partition": 0, "offset": 10},
            "recent_interest": {
                "definition_version": "1",
                "as_of": "2019-11-04T00:00:00Z",
                "available_at": "2019-11-04T00:01:00Z",
            },
            "today_interest": {"revisions": {"2019-11-05": {"run_id": "run-rpl", "revision": 3}}},
            "user_batch": {
                "definition_version": "1",
                "as_of": "2019-11-05T00:00:00Z",
                "available_at": "2019-11-05T00:01:00Z",
            },
            "candidate_batches": [{
                "definition_version": "1",
                "as_of": "2019-11-05T00:00:00Z",
                "available_at": "2019-11-05T00:01:00Z",
            }],
            "popularity_as_of_at": "2019-11-05T00:00:00Z",
        }
        snapshot = {
            "session_id": "2019-Nov.csv.gz:100",
            "processed_position": {"run_id": "run-rpl", "partition": 0, "offset": 10},
            "feature_record": feature_record,
        }

        async def fake_read(request, payload, pinned):
            return dict(snapshot)

        def fake_rank(pinned, snap, rows):
            return {
                "rec_model_version": pinned.version.rec_model_version,
                "retriever_version": pinned.version.retriever_version,
                "ranker_version": pinned.version.ranker_version,
                "ranking_mode": "protected_interest_then_lightgbm",
                "recommendations": ["1004741"],
                "items": [{"item_id": "1004741", "rank": 1, "reason": "최근 관심 상품과 함께 관심받은 상품"}],
                "candidate_count": 1,
            }

        self.app.state.request_bundles = SimpleNamespace(pin=lambda: bundle)
        self.app.state.relation_pool = object()
        self.app.state.read_session_inputs = fake_read
        self.app.state.interest_item_ids = lambda snap: [1004856]
        self.app.state.rank_recommendations = fake_rank

        with patch.object(rec_main, "read_neighbors_async", AsyncMock(return_value={1004856: [(1004741, 0.9)]})), \
             self.assertLogs("uvicorn.error", level="INFO") as logs:
            status, body = await _call_asgi(self.app, {
                "source": "replay",
                "user_id": "512345949",
                "replay_status": "replaying",
                "replay_run_id": "run-rpl",
                "replay_at": "2019-11-05T12:00:00Z",
                "page": "detail",
                "current_product_id": 1004856,
            })

        self.assertEqual(status, 200)
        self.assertIs(body["is_fallback"], False)
        self.assertEqual(body["session_id"], "2019-Nov.csv.gz:100")
        self.assertEqual(body["feature_record"], feature_record)
        self.assertNotIn("screen_session_id", body)
        self.assertNotIn("screen_writer_run_id", body)
        self.assertTrue(any("recommendation_features " in line for line in logs.output), logs.output)

    async def test_replay_fallback_includes_reason_and_version_metadata(self):
        status, body = await _call_asgi(self.app, {
            "source": "replay",
            "user_id": "512345949",
            "replay_status": "replaying",
            "replay_run_id": "run-rpl",
            "replay_at": "2019-11-05T12:00:00Z",
            "page": "detail",
            "current_product_id": 1004856,
        })
        self.assertEqual(status, 200)
        self.assertIs(body["is_fallback"], True)
        self.assertEqual(body["fallback_reason"], "bundle_unavailable")
        self.assertTrue(body["rec_model_version"])
        self.assertTrue(body["feature_as_of_at"])

    async def test_web_default_responses_keep_backward_compatible_fields_and_invalid_source_returns_422(self):
        bundle = _make_bundle()
        snapshot = {
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-web", "partition": 0, "offset": 2},
            "feature_record": {"feature_revision": "run-web:0:2"},
        }

        async def fake_read(request, payload, pinned):
            return dict(snapshot)

        def fake_rank(pinned, snap, rows):
            return {
                "rec_model_version": pinned.version.rec_model_version,
                "retriever_version": pinned.version.retriever_version,
                "ranker_version": pinned.version.ranker_version,
                "ranking_mode": "protected_interest_then_lightgbm",
                "recommendations": ["1004741"],
                "items": [{"item_id": "1004741", "rank": 1, "reason": "최근 관심 상품과 함께 관심받은 상품"}],
                "candidate_count": 1,
            }

        status_fb, body_fb = await _call_asgi(self.app, {
            "raw_session_id": "web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
            "pending": False,
            "last_action_position": {"run_id": "run-web", "partition": 0, "offset": 2},
        })
        self.assertEqual(status_fb, 200)
        self.assertIs(body_fb["is_fallback"], True)
        self.assertEqual(body_fb["fallback_reason"], "bundle_unavailable")
        self.assertNotIn("feature_record", body_fb)

        self.app.state.request_bundles = SimpleNamespace(pin=lambda: bundle)
        self.app.state.relation_pool = object()
        self.app.state.read_session_inputs = fake_read
        self.app.state.interest_item_ids = lambda snap: [1004856]
        self.app.state.rank_recommendations = fake_rank

        with patch.object(rec_main, "read_neighbors_async", AsyncMock(return_value={1004856: [(1004741, 0.9)]})):
            status_ok, body_ok = await _call_asgi(self.app, {
                "raw_session_id": "web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
                "pending": False,
                "last_action_position": {"run_id": "run-web", "partition": 0, "offset": 2},
            })
        self.assertEqual(status_ok, 200)
        self.assertIs(body_ok["is_fallback"], False)
        self.assertEqual(body_ok["screen_session_id"], "web:s1")
        self.assertEqual(body_ok["screen_writer_run_id"], "run-web")
        self.assertNotIn("feature_record", body_ok)
        self.assertNotIn("session_id", body_ok)

        status_bad, _ = await _call_asgi(self.app, {"source": "invalid"})
        self.assertEqual(status_bad, 422)
