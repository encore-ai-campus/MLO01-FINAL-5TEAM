from datetime import datetime, timezone
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from redis.exceptions import ConnectionError as RedisConnectionError, WatchError

import feature_store
from online_features import (
    OnlineFeatureReadError,
    OnlineFeatureValueError,
    build_team_prior_interest,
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
        redis.hgetall = AsyncMock(return_value={})
        self.assertIsNone(await read_current_session(redis, "web-missing"))

        redis.hgetall = AsyncMock(return_value={
            "session_id": "web:s1",
            "processed_position": "run-1:2:41",
            "last_accepted_at": "2019-11-03T14:20:00Z",
            "purchased": "0",
        })
        current = await read_current_session(redis, "web-key")
        self.assertEqual(current, {
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-1", "partition": 2, "offset": 41},
            "last_accepted_at": "2019-11-03T14:20:00Z",
            "purchased": False,
        })

        redis.hgetall = AsyncMock(side_effect=RedisConnectionError("vpn down"))
        with self.assertRaises(OnlineFeatureReadError):
            await read_current_session(redis, "web-key")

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
        anon_redis.pipeline.return_value = anon_pipe
        anon = await read_session_features(anon_redis, "sess-curr", None, "1", replay_time)
        anon_redis.pipeline.assert_called_once_with(transaction=True)
        self.assertIn(("hgetall", "rec:feat:session:sess-curr"), anon_pipe.commands)
        self.assertIn(("lrange", "rec:feat:session:sess-curr:events", 0, -1), anon_pipe.commands)
        self.assertIsNone(anon["purchase_history"])
        self.assertEqual(anon["session"]["feature_revision"], "run-1:0:5")
        self.assertEqual(anon["session"]["as_of"], "2019-11-05T11:59:59Z")
        self.assertEqual(anon["session"]["available_at"], "2019-11-05T12:00:00Z")
        self.assertEqual(anon["session"]["recent_viewed_products"], ["1002", "1001"])
        self.assertEqual([e["action"] for e in anon["events"]], [0, 1])
        self.assertEqual([e["product_id"] for e in anon["events"]], [1001, 1002])
        self.assertEqual([e["order"] for e in anon["events"]], [0, 1])
        self.assertEqual(anon["anchor_event"]["event_id"], "e2")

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
        user_redis.pipeline.return_value = user_pipe
        res = await read_session_features(user_redis, "sess-curr", "web-7", "1", replay_time)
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
        redis.pipeline.return_value = pipe
        batches = await read_candidate_features(redis, ["1001", 1001, "9999"], "1")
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
            await read_candidate_features(redis, ["1001"], "1")


class OnlineSessionAndFeatureStoreTests(unittest.IsolatedAsyncioTestCase):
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

        # Merge browser 30-day purchases with authenticated user purchases into excluded_ids
        payload = {
            "raw_session_id": "web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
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
        history = {
            "origin_partition": 0,
            "origin_offset": 2,
            "event_time": at.isoformat(),
            "history": [{
                "session_start_event_id": "web:s1",
                "event_id": "web:s1",
                "event_time": at.isoformat(),
                "source": "web",
                "event_seq": 1,
                "event_type": "view",
                "product_id": "1001",
                "user_id": "web-7",
            }],
            "purchases": {
                "2001": (at.timestamp() - 31 * 86400),  # expired
                "2002": (at.timestamp() - 60),          # valid browser purchase
            },
        }
        result = {
            "session": {
                "feature_revision": "run-1:0:2",
                "as_of": at.isoformat(),
                "available_at": at.isoformat(),
                "features": {"session_start_event_id": "web:s1", "last_event_id": "web:s1", "event_count": 1},
                "recent_viewed_products": ["1001"],
            },
            "purchase_history": {
                "items": {"3001": at.isoformat()},
                "last_positions": {0: {"run_id": "run-1", "partition": 0, "offset": 2}},
            },
            "interest_products": [],
            "user_batch": None,
            "recent_interest": None,
            "today_interest": None,
        }
        snap_auth = online_session._build_snapshot(payload, current, result, history, "web-7", "run-1", at)
        self.assertEqual(snap_auth["browser_purchases"], [2002])
        self.assertEqual(snap_auth["user_purchases"], [3001])
        self.assertEqual(snap_auth["excluded_ids"], [2002, 3001])

        anon_history = {**history, "history": [{**history["history"][0], "user_id": None}]}
        snap_anon = online_session._build_snapshot(
            payload, current, {**result, "purchase_history": None}, anon_history, None, "run-1", at
        )
        self.assertEqual(snap_anon["user_purchases"], [])
        self.assertEqual(snap_anon["excluded_ids"], [2002])

    async def test_read_session_inputs_watch_conflict_skips_after_retry(self):
        request = SimpleNamespace(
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
        guard_pipe = _FakeAsyncPipeline([["web:s1", "run-1:0:2", "2019-11-03T14:20:00Z"], None])
        store = MagicMock()
        store.pipeline.return_value = guard_pipe
        current_ok = {
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-1", "partition": 0, "offset": 2},
            "last_accepted_at": "2019-11-03T14:20:00Z",
            "purchased": False,
        }
        empty_features = {"session": {}, "events": [], "anchor_event": None, "today_interest": None}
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

        # Mid-session login: request says user_id="web-99", but anchor event has user_id=None -> empty prior & purchases
        anon_anchor_events = [
            json.dumps({
                "event_id": "sess-mid",
                "product_id": "1001",
                "event_type": "view",
                "occurred_at": "2019-11-05T12:00:00Z",
                "user_id": None,
                "session_id": "sess-mid",
            })
        ]
        pipe_anon_anchor = _FakeAsyncPipeline([
            {}, [], anon_anchor_events,
            {"items": json.dumps({"999": "2019-11-05T11:00:00Z"}), "last_positions": json.dumps({"0": "run-1:0:1"})},
            [None, None, None, None], [None, None, None, None], None, {}, (None, None, None), (None, None, None),
        ])
        redis_mock = MagicMock()
        redis_mock.pipeline.return_value = pipe_anon_anchor
        res_anon = await read_session_features(redis_mock, "sess-mid", "web-99", "1", "2019-11-05T12:00:00Z")
        self.assertIsNone(res_anon["purchase_history"])
        self.assertEqual(res_anon["interest_products"], [])
        self.assertEqual(res_anon["team_prior_interest"].items, {})

        # Mid-session mismatch: request has "web-99", anchor has "web-7" -> re-reads keys for "web-7"
        user7_events = [
            json.dumps({
                "event_id": "sess-mid2",
                "product_id": "1001",
                "event_type": "view",
                "occurred_at": "2019-11-05T12:05:00Z",
                "user_id": "web-7",
                "session_id": "sess-mid2",
            })
        ]
        pipe_req99 = _FakeAsyncPipeline([
            {}, [], user7_events, {}, [None, None, None, None], [None, None, None, None], None, {}, (None, None, None), (None, None, None),
        ])
        pipe_anchor7 = _FakeAsyncPipeline([
            {}, [], user7_events,
            {"items": json.dumps({"777": "2019-11-05T11:00:00Z"}), "last_positions": json.dumps({"0": "run-1:0:1"})},
            [None, None, None, None], [None, None, None, None], None, {}, (None, None, None), (None, None, None),
        ])
        redis_mock2 = MagicMock()
        redis_mock2.pipeline.side_effect = [pipe_req99, pipe_anchor7]
        res_anchor7 = await read_session_features(redis_mock2, "sess-mid2", "web-99", "1", "2019-11-05T12:00:00Z")
        self.assertEqual(list(res_anchor7["purchase_history"]["items"].keys()), ["777"])
        self.assertEqual(res_anchor7["feature_read_at"], datetime(2019, 11, 5, 12, 5, 0, tzinfo=timezone.utc))
        self.assertIn(("hgetall", "rec:feat:user:web-7:purchased"), pipe_anchor7.commands)
