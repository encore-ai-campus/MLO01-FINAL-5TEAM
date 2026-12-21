from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError, WatchError

import feature_store
from online_features import (
    OnlineFeatureReadError,
    OnlineFeatureValueError,
    RedisNotReadyError,
    build_team_prior_interest,
    check_redis_recovery_ready,
    compute_feature_read_at,
    is_action_applied,
    parse_session_events,
    read_candidate_features,
    read_current_session,
    read_session_features,
)
import online_session
from serving_tasks import PersonalizationSkipped


class _FakeAsyncPipeline:
    def __init__(self, responses, *, watch_error_on_exec=False):
        self.responses = list(responses)
        self.watch_error_on_exec = watch_error_on_exec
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

    def info(self, section):
        self.commands.append(("info", section))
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
        if self.watch_error_on_exec:
            raise WatchError("watched key modified")
        return self.responses


class OnlineFeaturesContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_current_session_and_is_action_applied_and_error_boundary(self):
        self.assertTrue(
            is_action_applied(
                {"run_id": "run-1", "partition": 2, "offset": 41},
                {"run_id": "run-1", "partition": 2, "offset": 41},
            )
        )
        self.assertFalse(
            is_action_applied(
                {"run_id": "run-1", "partition": 2, "offset": 40},
                {"run_id": "run-1", "partition": 2, "offset": 41},
            )
        )
        self.assertFalse(
            is_action_applied(
                {"run_id": "run-1", "partition": 2, "offset": 41},
                {"run_id": "run-1", "partition": 2, "offset": 41},
                pending=True,
            )
        )
        self.assertFalse(is_action_applied(None, {"run_id": "run-1", "partition": 2, "offset": 41}))

        redis = AsyncMock()
        redis.connection_pool.connection_kwargs = {"db": 0}
        redis.hgetall = AsyncMock(return_value={})
        self.assertIsNone(await read_current_session(redis, "web-missing", replay_run_id="run-1"))

        redis.hgetall = AsyncMock(return_value={
            "session_id": "web:s1",
            "processed_position": "run-1:2:41",
            "last_accepted_at": "2019-11-03T14:20:00Z",
            "purchased": "0",
        })
        current = await read_current_session(redis, "web-key", replay_run_id="run-1")
        redis.hgetall.assert_awaited_once_with("rec:feat:current_session:web-key")
        self.assertEqual(current, {
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-1", "partition": 2, "offset": 41},
            "last_accepted_at": "2019-11-03T14:20:00Z",
            "purchased": False,
        })

        redis.hgetall = AsyncMock(side_effect=RedisConnectionError("vpn down"))
        with self.assertRaises(OnlineFeatureReadError):
            await read_current_session(redis, "web-key", replay_run_id="run-1")

    async def test_read_session_features_30d_filter_visibility_and_interest_split(self):
        replay_time = "2019-11-05T12:00:00Z"
        raw_events_anon = [
            json.dumps({
                "event_id": "sess-curr",
                "product_id": "1001",
                "event_type": "view",
                "occurred_at": "2019-11-05T11:59:59.987Z",
                "user_id": None,
                "session_id": "sess-curr",
            }),
            json.dumps({
                "event_id": "e2",
                "product_id": "1002",
                "event_type": "cart",
                "occurred_at": "2019-11-05T12:00:00.456Z",
                "user_id": None,
                "session_id": "sess-curr",
            }),
        ]
        # Anonymous user: no purchase_history / user hashes read; :events read in same MULTI/EXEC
        anon_pipe = _FakeAsyncPipeline([
            {
                "features": json.dumps({"view_count": 2}),
                "as_of": "2019-11-05T11:59:59Z",
                "available_at": "2019-11-05T12:00:00Z",
                "feature_revision": "run-1:0:5",
            },
            ["1002", "1001"],
            raw_events_anon,
        ])
        anon_redis = MagicMock()
        anon_redis.connection_pool.connection_kwargs = {"db": 0}
        anon_redis.pipeline.return_value = anon_pipe
        anon = await read_session_features(
            anon_redis, "sess-curr", None, "1", replay_time, replay_run_id="run-1",
        )
        anon_redis.pipeline.assert_called_once_with(transaction=True)
        self.assertIn(("hgetall", "rec:feat:session:sess-curr"), anon_pipe.commands)
        self.assertIn(("lrange", "rec:feat:session:sess-curr:events", 0, -1), anon_pipe.commands)
        self.assertIsNone(anon["purchase_history"])
        self.assertEqual(anon["session"]["feature_revision"], "run-1:0:5")
        self.assertEqual(anon["session"]["as_of"], "2019-11-05T11:59:59Z")
        self.assertEqual(anon["session"]["available_at"], "2019-11-05T12:00:00Z")
        self.assertEqual(anon["session"]["recent_viewed_products"], ["1002", "1001"])
        self.assertEqual(anon["current_events"], [json.loads(event) for event in raw_events_anon])
        # The serving adapter now owns model conversion; the shared reader returns DE events.
        events = parse_session_events(anon["current_events"])
        self.assertEqual([e["action"] for e in events], [0, 1])
        self.assertEqual([e["product_id"] for e in events], [1001, 1002])
        self.assertEqual([e["order"] for e in events], [0, 1])
        self.assertEqual(events[-1]["event_id"], "e2")

        # Authenticated user: 30d expiry filter + unpublished current interest falls back to :previous
        # + previous-day & today interest split between current_session and previous_sessions
        raw_events_user = [
            json.dumps({
                "event_id": "sess-curr",
                "product_id": "2002",
                "event_type": "cart",
                "occurred_at": "2019-11-05T11:50:00.789Z",
                "user_id": "web-7",
                "session_id": "sess-curr",
            })
        ]
        bought_row = {
            "items": json.dumps({
                "900": "2019-10-06T12:00:00Z",   # exactly 30d ago -> excluded (cutoff < t)
                "901": "2019-10-06T12:00:01Z",   # within 30d -> kept
                "902": "2019-11-05T12:01:00Z",   # future -> excluded
            }),
            "last_positions": json.dumps({"0": "run-1:0:5"}),
        }
        unpublished_interest = [
            json.dumps([{"product_id": "1001", "views": 9, "carted": False, "event_time_utc": "2019-11-05T00:00:00Z"}]),
            "2019-11-05T00:00:00Z",
            "2019-11-05T12:00:00Z",  # available_at >= replay_time -> use previous
            "gen-new",
        ]
        prev_interest = [
            json.dumps([{"product_id": "1001", "views": 2, "carted": False, "event_time_utc": "2019-11-04T00:00:00Z"}]),
            "2019-11-04T00:00:00Z",
            "2019-11-04T00:01:00Z",
            "gen-prev",
        ]
        user_batch = {
            "features": json.dumps({"orders": 1}),
            "as_of": "2019-11-05T00:00:00Z",
            "available_at": "2019-11-05T00:01:00Z",
        }
        day_prev = (
            json.dumps({"products": {"2001": {"sess-old": {
                "views": 1, "carted": False, "event_type": "view",
                "event_time_utc": "2019-11-04T10:00:00Z", "order": ["2019-11-04T10:00:00Z", 0, "1"],
            }}}}),
            "1",
            "run-1",
        )
        day_curr = (
            json.dumps({"products": {"2002": {"sess-curr": {
                "views": 3, "carted": True, "event_type": "cart",
                "event_time_utc": "2019-11-05T11:50:00Z", "order": ["2019-11-05T11:50:00Z", 0, "5"],
            }}}}),
            "2",
            "run-1",
        )
        user_pipe = _FakeAsyncPipeline([
            {}, [], raw_events_user, bought_row, unpublished_interest, prev_interest, None, user_batch, day_prev, day_curr,
        ])
        user_redis = MagicMock()
        user_redis.connection_pool.connection_kwargs = {"db": 0}
        user_redis.pipeline.return_value = user_pipe
        res = await read_session_features(
            user_redis, "sess-curr", "web-7", "1", replay_time, replay_run_id="run-1",
        )
        self.assertIsNone(res["session"])
        self.assertEqual(list(res["purchase_history"]["items"].keys()), ["901"])
        self.assertEqual(res["recent_interest"]["as_of"], "2019-11-04T00:00:00Z")
        self.assertEqual(res["user_batch"]["definition_version"], "1")
        by_pid = {row["product_id"]: row for row in res["interest_products"]}
        self.assertIsNotNone(by_pid["1001"]["previous_sessions"])
        self.assertIsNotNone(by_pid["2001"]["previous_sessions"])
        self.assertIsNotNone(by_pid["2002"]["current_session"])
        self.assertIsNone(by_pid["2002"]["previous_sessions"])

    async def test_read_candidate_features_batch_dedup_missing_and_error(self):
        pipe = _FakeAsyncPipeline([
            {"features": json.dumps({"price_band": 2}), "as_of": "2019-11-03T00:00:00Z", "available_at": "2019-11-03T00:01:00Z"},
            {},
        ])
        redis = MagicMock()
        redis.connection_pool.connection_kwargs = {"db": 0}
        redis.pipeline.return_value = pipe
        batches = await read_candidate_features(
            redis, ["1001", 1001, "9999"], "1", replay_run_id="run-1",
        )
        self.assertEqual(pipe.commands, [
            ("hgetall", "rec:feat:item:v1:1001"),
            ("hgetall", "rec:feat:item:v1:9999"),
        ])
        self.assertEqual(batches["1001"]["definition_version"], "1")
        self.assertEqual(batches["1001"]["as_of"], "2019-11-03T00:00:00Z")
        self.assertIsNone(batches["9999"])

        failing_pipe = AsyncMock()
        failing_pipe.__aenter__ = AsyncMock(return_value=failing_pipe)
        failing_pipe.__aexit__ = AsyncMock(return_value=False)
        failing_pipe.hgetall = MagicMock()
        failing_pipe.execute = AsyncMock(side_effect=RedisConnectionError("timeout"))
        redis.pipeline.return_value = failing_pipe
        with self.assertRaises(OnlineFeatureReadError):
            await read_candidate_features(redis, ["1001"], "1", replay_run_id="run-1")


class OnlineSessionAndFeatureStoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # These fixtures test session consistency; the recovery contract has its own cases below.
        self.enterContext(patch.object(
            online_session, "check_redis_recovery_ready", AsyncMock(return_value="redis-test"),
        ))

    async def test_store_clock_db_selection_and_browser_user_purchase_merge(self):
        at = datetime(2019, 11, 3, 14, 20, 0, tzinfo=timezone.utc)
        self.assertEqual(
            online_session._store_clock({
                "replay_status": "replaying", "replay_run_id": "run-1", "replay_at": at.isoformat(),
            }),
            (0, "run-1", at),
        )
        db, run, live_at = online_session._store_clock({
            "replay_status": "no_replay", "replay_run_id": None, "replay_at": "2026-12-01T07:00:00Z",
        })
        self.assertEqual((db, run), (1, None))
        self.assertEqual(live_at.tzinfo, timezone.utc)

        for bad in (
            {"replay_status": "waiting_daily_batch", "replay_run_id": "run-1"},
            {"replay_status": "replaying", "replay_run_id": None},
            {},
        ):
            with self.subTest(bad=bad), self.assertRaises(PersonalizationSkipped) as ctx:
                online_session._store_clock(bad)
            self.assertEqual(ctx.exception.reason, "clock_unavailable")

        # Merge the official browser and user purchase records after the 30-day cutoff.
        raw_session_id = "web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47"
        payload = {
            "raw_session_id": raw_session_id,
            "last_action_position": {"run_id": "run-1", "partition": 0, "offset": 2},
            "replay_status": "replaying",
            "page": "home",
        }
        current = {
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-1", "partition": 0, "offset": 2},
            "last_accepted_at": at.isoformat(),
            "purchased": True,
        }
        event = {
            "session_start_event_id": "web:s1", "event_id": "web:s1",
            "event_time": at.isoformat(), "source": "web", "event_seq": 1,
            "event_type": "view", "product_id": "1001", "user_id": "web-7",
        }
        session_row = {
            "feature_revision": "run-1:0:2", "as_of": at.isoformat(), "available_at": at.isoformat(),
            "features": json.dumps({
                "session_start_event_id": "web:s1", "last_event_id": "web:s1", "event_count": 1,
            }),
        }
        browser_row = {
            "items": json.dumps({
                "2001": (at - timedelta(days=31)).isoformat(),
                "2002": (at - timedelta(seconds=60)).isoformat(),
                "2003": (at + timedelta(seconds=1)).isoformat(),
            }),
            "last_positions": json.dumps({"0": "run-1:0:2"}),
        }
        user_row = {
            "items": json.dumps({"3001": at.isoformat()}),
            "last_positions": json.dumps({"0": "run-1:0:2"}),
        }
        user_pipe = _FakeAsyncPipeline([
            session_row, ["1001"], [json.dumps(event)], browser_row, user_row,
            [None] * 4, [None] * 4, None, {}, (None, None, None), (None, None, None),
        ])
        store = MagicMock()
        store.connection_pool.connection_kwargs = {"db": 0}
        store.pipeline.return_value = user_pipe
        result = await read_session_features(
            store, "web:s1", "web-7", "1", at.isoformat(),
            replay_run_id="run-1", raw_session_id=raw_session_id,
        )
        self.assertIn(("hgetall", f"rec:feat:browser:{raw_session_id}:purchased"), user_pipe.commands)
        self.assertEqual(result["browser_purchases"], ["2002"])
        snap_auth = online_session._build_snapshot(payload, current, result, None, "web-7", "run-1", at)
        self.assertEqual(snap_auth["browser_purchases"], [2002])
        self.assertEqual(snap_auth["user_purchases"], [3001])
        self.assertEqual(snap_auth["excluded_ids"], [2002, 3001])

        anon_pipe = _FakeAsyncPipeline([
            session_row, ["1001"], [json.dumps({**event, "user_id": None})], browser_row,
        ])
        store.pipeline.return_value = anon_pipe
        anon_result = await read_session_features(
            store, "web:s1", None, "1", at.isoformat(),
            replay_run_id="run-1", raw_session_id=raw_session_id,
        )
        snap_anon = online_session._build_snapshot(
            payload, current, anon_result, None, None, "run-1", at,
        )
        self.assertEqual(snap_anon["user_purchases"], [])
        self.assertEqual(snap_anon["excluded_ids"], [2002])

    async def test_expired_login_uses_browser_actions_without_reopening_previous_user_history(self):
        at = "2019-11-03T14:20:00Z"
        sid = "web:s1"
        browser = "web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47"
        payload = {
            "source": "web", "page": "home", "raw_session_id": browser, "pending": False,
            "replay_status": "replaying", "replay_run_id": "run-1", "replay_at": at,
            "last_action_position": {"run_id": "run-1", "partition": 0, "offset": 2},
        }
        store = MagicMock()
        store.connection_pool.connection_kwargs = {"db": 0}
        store.hgetall = AsyncMock(return_value={
            "session_id": sid, "processed_position": "run-1:0:2", "last_accepted_at": at, "purchased": "0",
        })
        guard = _FakeAsyncPipeline([[sid, "run-1:0:2", at]])
        event = {"event_id": sid, "session_id": sid, "event_type": "view", "product_id": "1001",
                 "occurred_at": at, "user_id": "web-7"}
        features = _FakeAsyncPipeline([
            {"feature_revision": "run-1:0:2", "as_of": at, "available_at": at,
             "features": json.dumps({"session_start_event_id": sid, "last_event_id": sid, "event_count": 1})},
            ["1001"], [json.dumps(event)], {},
        ])
        store.pipeline.side_effect = [guard, features]
        request = SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(
            online_stores={0: store}, feature_definition_version="1",
        )))
        snapshot = await online_session.read_session_inputs(request, payload, None)
        self.assertEqual(online_session.interest_item_ids(snapshot), [1001])
        self.assertIsNone(snapshot["user_id"])
        self.assertIsNone(snapshot["anchor_event"]["user_id"])
        self.assertEqual(snapshot["prior_interest"], [])
        self.assertEqual(snapshot["user_purchases"], [])
        self.assertFalse(any("rec:feat:user:" in str(command) for command in features.commands))

    async def test_read_session_inputs_watch_conflict_skips_after_retry(self):
        request = SimpleNamespace(
            state=SimpleNamespace(),
            app=SimpleNamespace(
                state=SimpleNamespace(
                    online_stores={0: object()},
                    feature_definition_version="1",
                )
            )
        )
        payload = {
            "replay_status": "replaying",
            "replay_run_id": "run-1",
            "replay_at": "2019-11-03T14:20:00Z",
            "raw_session_id": "web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
            "pending": False,
            "last_action_position": {"run_id": "run-1", "partition": 0, "offset": 2},
        }
        with patch.object(online_session, "_read_consistent", AsyncMock(side_effect=[WatchError(), WatchError()])):
            with self.assertRaises(PersonalizationSkipped) as ctx:
                await online_session.read_session_inputs(request, payload, None)
        self.assertEqual(ctx.exception.reason, "session_changed")

    async def test_feature_clients_pins_sentinel_db_0_and_db_1(self):
        master_calls = []
        created_sentinels = []

        class FakeClient:
            def __init__(self, db):
                self.db = db
                self.closed = False

            async def aclose(self):
                self.closed = True

        class FakeSentinelNode:
            def __init__(self):
                self.closed = False

            async def aclose(self):
                self.closed = True

        class FakeSentinel:
            def __init__(self, nodes, **kwargs):
                self.nodes = nodes
                self.kwargs = kwargs
                self.sentinels = [FakeSentinelNode()]
                created_sentinels.append(self)

            def master_for(self, service_name, *, db):
                master_calls.append((service_name, db))
                return FakeClient(db)

        env = {
            "REC_FEATURE_SENTINELS": "10.0.0.1:26379,10.0.0.2:26379",
            "REC_FEATURE_MASTER_NAME": "mymaster",
            "REC_FEATURE_SENTINEL_PASSWORD": "spw",
            "REC_FEATURE_REDIS_PASSWORD": "rpw",
        }
        with patch.dict(os.environ, env, clear=False), \
             patch.object(feature_store, "Sentinel", FakeSentinel):
            async with feature_store.feature_clients() as clients:
                self.assertEqual(set(clients.keys()), {0, 1})
                self.assertEqual(clients[0].db, 0)
                self.assertEqual(clients[1].db, 1)
                self.assertEqual(master_calls, [("mymaster", 0), ("mymaster", 1)])
                self.assertEqual(created_sentinels[0].nodes, [("10.0.0.1", 26379), ("10.0.0.2", 26379)])
            self.assertTrue(clients[0].closed and clients[1].closed)
            self.assertTrue(created_sentinels[0].sentinels[0].closed)

    async def test_events_list_conversion_value_error_vs_read_error_and_empty_events_warning(self):
        parsed = parse_session_events([
            json.dumps({
                "event_id": "s1",
                "product_id": "1001",
                "event_type": "view",
                "occurred_at": "2019-11-03T14:20:11.999Z",
                "user_id": None,
                "session_id": "s1",
            }),
            json.dumps({
                "event_id": "e2",
                "product_id": "1002",
                "event_type": "purchase",
                "occurred_at": "2019-11-03T14:20:12.500Z",
                "user_id": "web-7",
                "session_id": "s1",
            }),
        ])
        self.assertEqual([(e["product_id"], e["action"], e["order"]) for e in parsed], [(1001, 0, 0), (1002, 2, 1)])
        # Milliseconds truncated to UTC integer seconds
        self.assertEqual(parsed[0]["ts"], int(datetime(2019, 11, 3, 14, 20, 11, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(parsed[1]["ts"], int(datetime(2019, 11, 3, 14, 20, 12, tzinfo=timezone.utc).timestamp()))

        for bad_items in (
            ["{bad-json"],
            [
                json.dumps({"event_id": "dup", "product_id": "1", "event_type": "view", "occurred_at": "2019-11-03T00:00:00Z"}),
                json.dumps({"event_id": "dup", "product_id": "2", "event_type": "view", "occurred_at": "2019-11-03T00:00:01Z"}),
            ],
            [
                json.dumps({"event_id": "e1", "product_id": "1", "event_type": "view", "occurred_at": "2019-11-03T00:00:10Z"}),
                json.dumps({"event_id": "e2", "product_id": "2", "event_type": "view", "occurred_at": "2019-11-03T00:00:09Z"}),
            ],
        ):
            with self.subTest(bad_items=bad_items), self.assertRaises(OnlineFeatureValueError) as ctx:
                parse_session_events(bad_items)
            self.assertNotIsInstance(ctx.exception, OnlineFeatureReadError)

        # Value error in read_session_inputs logs warning and skips with invalid_session_features
        request = SimpleNamespace(
            state=SimpleNamespace(),
            app=SimpleNamespace(state=SimpleNamespace(online_stores={0: object()}, feature_definition_version="1"))
        )
        payload = {
            "replay_status": "replaying",
            "replay_run_id": "run-1",
            "replay_at": "2019-11-03T14:20:00Z",
            "raw_session_id": "web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
            "pending": False,
            "last_action_position": {"run_id": "run-1", "partition": 0, "offset": 2},
        }
        with patch.object(online_session, "_read_consistent", AsyncMock(side_effect=OnlineFeatureValueError("bad list"))), \
             self.assertLogs("uvicorn.error", level="WARNING") as logs:
            with self.assertRaises(PersonalizationSkipped) as exc:
                await online_session.read_session_inputs(request, payload, None)
        self.assertEqual(exc.exception.reason, "invalid_session_features")
        self.assertTrue(any("online_feature_value_error" in line for line in logs.output), logs.output)

        # Empty events list when session_id exists -> warning + PersonalizationSkipped("empty_session_events")
        guard_pipe = _FakeAsyncPipeline([["web:s1", "run-1:0:2", "2019-11-03T14:20:00Z"]])
        store = MagicMock()
        store.pipeline.return_value = guard_pipe
        current_ok = {
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-1", "partition": 0, "offset": 2},
            "last_accepted_at": "2019-11-03T14:20:00Z",
            "purchased": False,
        }
        empty_features = {"session": {}, "current_events": [], "today_interest": None}
        with patch.object(online_session, "read_current_session", AsyncMock(return_value=current_ok)), \
             patch.object(online_session, "read_session_features", AsyncMock(return_value=empty_features)), \
             self.assertLogs("uvicorn.error", level="WARNING") as empty_logs:
            with self.assertRaises(PersonalizationSkipped) as empty_exc:
                await online_session._read_consistent(store, payload, payload["raw_session_id"], None, "run-1", datetime(2019, 11, 3, 14, 20, tzinfo=timezone.utc), "1")
        self.assertEqual(empty_exc.exception.reason, "empty_session_events")
        self.assertTrue(any("online_session_empty_events" in line for line in empty_logs.output), empty_logs.output)

    async def test_feature_read_at_lifts_and_mid_session_login_follows_anchor_user(self):
        replay_at = datetime(2019, 11, 3, 14, 0, 0, tzinfo=timezone.utc)
        anchor = {"event_id": "e2", "user_id": "web-7", "session_id": "web:s1", "ts": int(datetime(2019, 11, 3, 14, 5, 0, tzinfo=timezone.utc).timestamp())}
        prior_items = [
            {"product_id": "1001", "previous_sessions": {"views": 2, "carted": False, "event_time_utc": "2019-11-03T14:10:00Z"}}
        ]
        lifted = compute_feature_read_at(replay_at, anchor, prior_items)
        self.assertEqual(lifted, datetime(2019, 11, 3, 14, 10, 0, tzinfo=timezone.utc))
        team_prior = build_team_prior_interest(anchor, prior_items, lifted)
        self.assertEqual(team_prior.as_of, int(lifted.timestamp()))
        self.assertIn(1001, team_prior.items)

        # An accepted browser action can predate login or belong to the expired login.
        raw_session_id = "web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47"
        for anchor_user, session_id, anchor_at, expected_user, expected_bought in (
            (None, "sess-mid", "2019-11-05T12:00:00Z", None, []),
            ("web-7", "sess-mid2", "2019-11-05T12:05:00Z", None, []),
            ("web-99", "sess-mid3", "2019-11-05T12:07:00Z", "web-99", [999]),
        ):
            with self.subTest(anchor_user=anchor_user):
                current = {
                    "session_id": session_id,
                    "processed_position": {"run_id": "run-1", "partition": 0, "offset": 1},
                    "last_accepted_at": anchor_at, "purchased": False,
                }
                event = {
                    "event_id": session_id, "product_id": "1001", "event_type": "view",
                    "occurred_at": anchor_at, "user_id": anchor_user, "session_id": session_id,
                }
                session_row = {
                    "features": json.dumps({
                        "session_start_event_id": session_id, "last_event_id": session_id, "event_count": 1,
                    }),
                    "as_of": anchor_at, "available_at": anchor_at, "feature_revision": "run-1:0:1",
                }
                def user_values(product_id):
                    return [
                        {"items": json.dumps({product_id: "2019-11-05T11:00:00Z"}),
                         "last_positions": json.dumps({"0": "run-1:0:1"})},
                        [None] * 4, [None] * 4, None, {}, (None, None, None), (None, None, None),
                    ]

                # Read the request account, then browser-only features if the owner changed.
                guard = _FakeAsyncPipeline([[session_id, "run-1:0:1", anchor_at]])
                common = [session_row, [], [json.dumps(event)], {}]
                request_user = _FakeAsyncPipeline(common + user_values("999"))
                browser_only = _FakeAsyncPipeline(common)
                store = MagicMock()
                store.connection_pool.connection_kwargs = {"db": 0}
                previous = _FakeAsyncPipeline([])
                store.pipeline.side_effect = (
                    [previous, request_user, guard, browser_only] if expected_user is None else [guard, request_user]
                )
                store.hgetall = AsyncMock(return_value={
                    **current, "processed_position": "run-1:0:1", "purchased": "0",
                })
                request = SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(
                    online_stores={0: store}, feature_definition_version="1",
                )))
                payload = {
                    "replay_status": "replaying", "replay_run_id": "run-1",
                    "replay_at": "2019-11-05T12:00:00Z",
                    "raw_session_id": raw_session_id, "pending": False, "user_id": "web-99",
                    "last_action_position": {"run_id": "run-1", "partition": 0, "offset": 1},
                }
                read_features = online_session.read_session_features

                async def check_watch(client, sid, user, *args, **kwargs):
                    if user:
                        watched = previous.watched if expected_user is None else guard.watched
                        for day in ("2019-11-04", "2019-11-05"):
                            self.assertIn(f"rec:feat:user:{user}:interest_day:{day}", watched)
                    return await read_features(client, sid, user, *args, **kwargs)

                with patch.object(online_session, "read_session_features", check_watch):
                    snapshot = await online_session.read_session_inputs(request, payload, None)
                if expected_user is None:
                    self.assertFalse(any("user:web-99:" in key for key in guard.watched))
                self.assertEqual(snapshot["user_id"], expected_user)
                self.assertEqual(snapshot["anchor_event"]["user_id"], expected_user)
                self.assertEqual(online_session.interest_item_ids(snapshot), [1001])
                self.assertEqual(snapshot["user_purchases"], expected_bought)
                self.assertEqual(snapshot["excluded_ids"], expected_bought)
                self.assertEqual(snapshot["interest_products"], [])
                self.assertEqual(snapshot["team_prior_interest"].items, {})
                self.assertEqual(
                    snapshot["feature_read_at"], datetime.fromisoformat(anchor_at.replace("Z", "+00:00")),
                )
                self.assertIn(("hgetall", "rec:feat:user:web-99:purchased"), request_user.commands)
                self.assertEqual(bool(browser_only.commands), expected_user is None)
                self.assertFalse(any("rec:feat:user:" in str(command) for command in browser_only.commands))
                self.assertFalse(any("rec:feat:user:web-7:" in key for key in guard.watched))

    def test_common_interest_reader_uses_shared_libs_module(self):
        import libs.features.recommendation_interest as shared_interest
        import data06.online_features as common
        import data06.online_features.interest as common_interest

        self.assertIs(common_interest.merge_interest, shared_interest.merge_interest)
        self.assertIs(common_interest.split_interest, shared_interest.split_interest)
        self.assertIs(common.split_interest, shared_interest.split_interest)

    def test_web_reexports_common_public_readers_and_their_exception(self):
        import data06.online_features as common
        import online_features as web

        for name in (
            "read_current_session", "read_session_features", "read_candidate_features",
            "is_action_applied", "OnlineFeatureReadError",
        ):
            with self.subTest(name=name):
                self.assertIs(getattr(web, name), getattr(common, name))
        self.assertTrue(issubclass(web.RedisNotReadyError, common.OnlineFeatureReadError))


class RedisRecoveryReadyContractTests(unittest.IsolatedAsyncioTestCase):
    def client(self, marker, *, db=0, server_run_id="redis-current"):
        client = MagicMock()
        client.connection_pool.connection_kwargs = {"db": db}
        pipe = _FakeAsyncPipeline([{"run_id": server_run_id}, marker])
        client.pipeline.return_value = pipe
        return client, pipe

    @staticmethod
    def marker(**overrides):
        return {
            "redis_run_id": "redis-current", "checked_at": "2026-12-04T01:02:03Z",
            "replay_run_id": "replay-205", **overrides,
        }

    async def test_uses_selected_database_and_one_atomic_server_marker_read(self):
        replay, replay_pipe = self.client(self.marker())
        live, live_pipe = self.client(self.marker(replay_run_id=""), db=1)
        clients = {0: replay, 1: live}
        self.assertEqual(
            await check_redis_recovery_ready(clients, replay_run_id="replay-205"), "redis-current",
        )
        replay.pipeline.assert_called_once_with(transaction=True)
        self.assertEqual(replay_pipe.commands, [("info", "server"), ("hgetall", "rec:redis:recovered")])
        live.pipeline.assert_not_called()
        self.assertEqual(await check_redis_recovery_ready(clients, replay_run_id=None), "redis-current")
        live.pipeline.assert_called_once_with(transaction=True)
        self.assertEqual(live_pipe.commands, replay_pipe.commands)

    async def test_missing_extra_or_incomplete_marker_never_grants_readiness(self):
        valid = self.marker()
        markers = [{}, {**valid, "manifest_sha256": "unexpected"}]
        markers.extend({key: value for key, value in valid.items() if key != omitted} for omitted in valid)
        for marker in markers:
            with self.subTest(marker=marker):
                client, _ = self.client(marker)
                with self.assertRaises(RedisNotReadyError):
                    await check_redis_recovery_ready(client, replay_run_id="replay-205")

    async def test_checked_at_must_be_an_explicit_utc_timestamp(self):
        for timestamp in (
            "", "invalid", "2026-12-04", "2026-12-04T01:02:03",
            "2026-12-04T01:02:03+09:00", "2026-02-30T01:02:03Z", None, 123,
        ):
            with self.subTest(timestamp=timestamp):
                client, _ = self.client(self.marker(checked_at=timestamp))
                with self.assertRaises(RedisNotReadyError):
                    await check_redis_recovery_ready(client, replay_run_id="replay-205")
        for timestamp in ("2026-12-04T01:02:03Z", "2026-12-04T01:02:03.123456+00:00"):
            with self.subTest(timestamp=timestamp):
                client, _ = self.client(self.marker(checked_at=timestamp))
                self.assertEqual(
                    await check_redis_recovery_ready(client, replay_run_id="replay-205"), "redis-current",
                )

    async def test_restart_or_wrong_replay_identity_blocks_both_databases(self):
        cases = (
            (self.marker(redis_run_id="redis-old-rdb"), 0, "replay-205", "redis-current"),
            (self.marker(), 0, "replay-205", ""),
            (self.marker(replay_run_id="replay-old"), 0, "replay-205", "redis-current"),
            (self.marker(replay_run_id=""), 0, "replay-205", "redis-current"),
            (self.marker(), 1, None, "redis-current"),
            (self.marker(replay_run_id="", redis_run_id="redis-old-rdb"), 1, None, "redis-current"),
        )
        for marker, db, replay_run_id, identity in cases:
            with self.subTest(db=db, marker=marker, identity=identity):
                client, _ = self.client(marker, db=db, server_run_id=identity)
                with self.assertRaises(RedisNotReadyError):
                    await check_redis_recovery_ready(client, replay_run_id=replay_run_id)

    async def test_fixed_database_contract_is_preserved(self):
        client, _ = self.client(self.marker(), db=0)
        with self.assertRaises(ValueError):
            await check_redis_recovery_ready(client, replay_run_id=None)
        with self.assertRaises(ValueError):
            await check_redis_recovery_ready(client, replay_run_id="")

    async def test_transport_errors_remain_distinct_from_unverified_recovery(self):
        for error in (RedisConnectionError("redis stopped"), RedisTimeoutError("VPN blackhole")):
            with self.subTest(error=type(error).__name__):
                client, pipe = self.client(self.marker())
                pipe.execute = AsyncMock(side_effect=error)
                with self.assertRaises(OnlineFeatureReadError) as raised:
                    await check_redis_recovery_ready(client, replay_run_id="replay-205")
                self.assertNotIsInstance(raised.exception, RedisNotReadyError)
                self.assertIs(raised.exception.__cause__, error)

    async def test_direct_clients_keep_database_pins_and_finite_socket_budgets(self):
        env = {
            "REC_FEATURE_REDIS_URL": "redis://127.0.0.1:6379/0",
            "REC_FEATURE_SENTINELS": "",
            "REC_FEATURE_REDIS_CONNECT_TIMEOUT_S": "0.25",
            "REC_FEATURE_REDIS_SOCKET_TIMEOUT_S": "0.5",
        }
        with patch.dict(os.environ, env, clear=True):
            async with feature_store.feature_clients() as clients:
                for db, client in clients.items():
                    options = client.connection_pool.connection_kwargs
                    self.assertEqual(options["db"], db)
                    self.assertEqual(options["socket_connect_timeout"], .25)
                    self.assertEqual(options["socket_timeout"], .5)
                    self.assertIs(options["socket_keepalive"], True)
                    self.assertEqual(options["health_check_interval"], 15)

    async def test_invalid_socket_budgets_fail_before_connecting(self):
        for setting in ("REC_FEATURE_REDIS_CONNECT_TIMEOUT_S", "REC_FEATURE_REDIS_SOCKET_TIMEOUT_S"):
            for value in ("0", "-1", "nan", "inf", "invalid"):
                with self.subTest(setting=setting, value=value), patch.dict(os.environ, {
                    "REC_FEATURE_REDIS_URL": "redis://127.0.0.1:6379/0", setting: value,
                }, clear=True):
                    with self.assertRaises(ValueError):
                        async with feature_store.feature_clients():
                            self.fail("Invalid time budget must not initialize serving clients")
