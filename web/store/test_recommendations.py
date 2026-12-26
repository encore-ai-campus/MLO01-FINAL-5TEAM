import io
import json
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from django.test import SimpleTestCase, override_settings
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError

from .replay_clock import CURRENT_CLOCK_KEY, READ_CLOCK, ReplayClock, ReplayClockUnavailable, read_clock
from .recommendations import recommendation_screen_token
from .screen_events import SESSION_COOKIE


@override_settings(RECOMMENDATION_API_HOST="recommendation-api:8000", REC_REQUEST_TIMEOUT_S=4.5)
class RecommendationProxyTests(SimpleTestCase):
    def test_keepalive_only_after_verified_success_and_never_for_coupon(self):
        from . import recommendations as proxy

        self.enterContext(patch.object(proxy, "_upstream", SimpleNamespace()))
        self.enterContext(patch.object(proxy, "select", return_value=([], [], [])))
        client = self.client_socket
        def response(rid):
            result = io.BytesIO(json.dumps({"request_id": rid}).encode())
            result.status = 200
            result.will_close = False
            return result
        client.getresponse.side_effect = [response("a"), response("b"), response("bad"), response("d")]
        path = "/internal/recommendations"
        proxy.internal_request(path, "a", {}, timeout=1)
        proxy.internal_request(path, "b", {}, timeout=1)
        self.assertEqual(self.connect.call_count, 1)
        with self.assertRaises(ValueError):
            proxy.internal_request(path, "c", {}, timeout=1)
        self.assertIsNone(proxy._upstream.idle)
        self.assertEqual(client.close.call_count, 1)
        proxy.internal_request("/internal/screen/coupon", "d", {}, timeout=1)
        self.assertEqual(self.connect.call_count, 2)
        self.assertEqual(client.close.call_count, 2)

    def test_only_enabled_home_requests_opt_in_to_internal_draw(self):
        from . import recommendations as proxy

        path = "/internal/recommendations"
        home = dict(page="home", raw_session_id="web-demo", replay_status="replaying", replay_run_id="demo")
        for flag, route, changes, expected in (
            ("0", path, {}, None), ("1", path, {}, "1"),
            ("1", path, {"replay_status": "operator_paused"}, "1"),
            ("1", path, {"replay_status": "no_replay"}, None),
            ("1", path, {"popular_only": True}, None),
            ("1", path, {"page": "list"}, None),
            ("1", "/internal/screen/reflection", {}, None),
        ):
            with self.subTest(flag=flag, route=route, changes=changes), patch.dict(
                os.environ, REC_HOME_EXPLORATION_ENABLED=flag
            ):
                self.reply(200, {"request_id": "a"})
                context = {**home, **changes}
                proxy.internal_request(route, "a", context, timeout=1)
                sent = self.client_socket.request.call_args.kwargs
                self.assertEqual(sent["headers"].get("X-Home-Exploration"), expected)
                self.assertEqual(json.loads(sent["body"]), context)

    def test_stale_socket_is_discarded_and_post_is_not_replayed(self):
        from . import recommendations as proxy

        cached = Mock()
        idle = (os.getpid(), "recommendation-api:8000", proxy.perf_counter(), cached)
        self.enterContext(patch.object(proxy, "_upstream", SimpleNamespace(idle=idle)))
        self.enterContext(patch.object(proxy, "select", return_value=([cached.sock], [], [])))
        self.client_socket.request.side_effect = ConnectionResetError()
        with self.assertRaises(ConnectionResetError):
            proxy.internal_request("/internal/recommendations", "a", {}, timeout=1)
        cached.close.assert_called_once()
        self.client_socket.request.assert_called_once()
        self.client_socket.close.assert_called_once()

    def setUp(self):
        no_clock = patch.dict(os.environ, {"REDIS_URL": ""})
        no_clock.start()
        self.addCleanup(no_clock.stop)
        token = patch("store.recommendations.Path.read_text", return_value="unit-token\n")
        self.token = token.start()
        self.addCleanup(token.stop)
        connection = patch("store.recommendations.HTTPConnection")
        self.connect = connection.start()
        self.addCleanup(connection.stop)
        self.client_socket = self.connect.return_value

    def reply(self, status, payload):
        upstream = io.BytesIO(json.dumps(payload).encode())
        upstream.status = status
        self.client_socket.getresponse.return_value = upstream

    def test_internal_failures_share_safe_fields(self):
        from .recommendations import internal_request, UpstreamRejected
        self.reply(503, {"detail": "sensitive-body"})
        with self.assertLogs("store.recommendations", "WARNING") as logs:
            response = self.client.get("/api/recommendations/")
        self.assertEqual(response.status_code, 502)
        self.assertIn("status=502 kind=recommendation stage=recommendation_api", logs.output[0])
        self.assertIn("request_id=" + response.json()["request_id"], logs.output[0])
        self.reply(503, {"detail": "sensitive-body"})
        with self.assertLogs("store.recommendations", "WARNING") as coupon_logs:
            with self.assertRaises(UpstreamRejected):
                internal_request("/internal/screen/coupon", "test-id", {"raw_session_id": "secret-id"}, timeout=1)
        self.assertIn("status=200 kind=coupon stage=coupon_api", coupon_logs.output[0])
        for line in logs.output + coupon_logs.output:
            for field in ("upstream_status=503", "error=UpstreamRejected", "elapsed_ms=", "service=store"):
                self.assertIn(field, line)
            for secret in ("sensitive-body", "secret-id", "unit-token"):
                self.assertNotIn(secret, line)

    def test_success_forwards_token_and_returns_correlated_response(self):
        request_id = UUID("c1000000-0000-4000-8000-000000000001")
        payload = {"request_id": str(request_id), "status": "fallback", "is_fallback": True,
                   "recommendations": ["1004856"]}
        self.reply(200, payload)
        with patch("store.recommendations.uuid4", return_value=request_id):
            response = self.client.get("/api/recommendations/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), payload)
        self.connect.assert_called_once_with("recommendation-api:8000", timeout=2)
        self.client_socket.request.assert_called_once_with(
            "POST", "/internal/recommendations",
            headers={"Authorization": "Bearer unit-token", "X-Request-ID": str(request_id)},
        )
        self.client_socket.sock.settimeout.assert_called_once_with(5.5)
        self.client_socket.close.assert_called_once()

    def test_configured_clock_sends_replay_context_to_the_api(self):
        at = datetime(2019, 11, 2, tzinfo=timezone.utc)
        request_id = UUID("c1000000-0000-4000-8000-000000000002")
        outcomes = [
            ReplayClock("replaying", "A", at), ReplayClock("operator_paused", "A", at),
            ReplayClock("waiting_daily_batch", "A", at), ReplayClock("no_replay", None, at),
            ReplayClockUnavailable(),
        ]
        with patch.dict(os.environ, {"REDIS_URL": "redis://clock"}), patch(
            "store.recommendations.uuid4", return_value=request_id
        ):
            for clock in outcomes:
                with self.subTest(clock=clock), patch("store.recommendations.read_clock", side_effect=[clock]):
                    self.reply(200, {"request_id": str(request_id), "is_fallback": True})
                    response = self.client.get("/api/recommendations/")
                    self.assertEqual(response.status_code, 200)
                    options = self.client_socket.request.call_args.kwargs
                    self.assertEqual(options["headers"]["Content-Type"], "application/json")
                    expected = {"replay_status": "clock_unavailable"}
                    if isinstance(clock, ReplayClock):
                        expected = {"replay_status": clock.status}
                        if clock.run_id:
                            expected.update(replay_run_id="A", replay_at=at.isoformat())
                    self.assertEqual(json.loads(options["body"]), expected)

    def test_upstream_rejection_becomes_502(self):
        for status in (401, 503):
            with self.subTest(status=status):
                self.reply(status, {"detail": "private upstream response"})
                response = self.client.get("/api/recommendations/")
                self.assertEqual(response.status_code, 502)
                self.assertNotIn(b"private upstream", response.content)

    def test_only_redis_clock_timeout_is_forwarded_as_timeout_reason(self):
        request_id = UUID("c1000000-0000-4000-8000-000000000003")
        for error, expected_reason in (
            (RedisTimeoutError("private connection details"), "redis_timeout"),
            (RedisConnectionError("connection refused"), None),
            (UnicodeError("unreadable clock"), None),
        ):
            with self.subTest(error=type(error).__name__):
                store = Mock()
                store.eval.side_effect = error
                self.reply(200, {"request_id": str(request_id), "is_fallback": True})
                with patch.dict(os.environ, {"REDIS_URL": "redis://clock"}), patch(
                    "store.replay_clock.redis_client", return_value=store,
                ), patch("store.recommendations.uuid4", return_value=request_id):
                    response = self.client.get("/api/recommendations/")
                self.assertEqual(response.status_code, 200)
                sent = json.loads(self.client_socket.request.call_args.kwargs["body"])
                expected = {"replay_status": "clock_unavailable"}
                if expected_reason:
                    expected["clock_failure_reason"] = expected_reason
                self.assertEqual(sent, expected)
                self.assertNotIn(b"private connection details", response.content)
                store.eval.assert_called_once_with(READ_CLOCK, 1, CURRENT_CLOCK_KEY)

    def test_cached_clock_failure_preserves_timeout_reason_and_original_cause(self):
        for original, reason in (
            (RedisTimeoutError("stalled socket"), "redis_timeout"),
            (RedisConnectionError("stopped Redis"), None),
        ):
            with self.subTest(error=type(original).__name__):
                request = SimpleNamespace()
                store = Mock()
                store.eval.side_effect = original
                with self.assertRaises(ReplayClockUnavailable) as first:
                    read_clock(request, client=store)
                with self.assertRaises(ReplayClockUnavailable) as second:
                    read_clock(request, client=store)
                self.assertEqual(str(first.exception), "현재 재생 상태를 읽을 수 없습니다.")
                self.assertEqual(str(second.exception), "이 요청에서 재생 상태를 읽을 수 없습니다.")
                self.assertEqual(first.exception.failure_reason, reason)
                self.assertEqual(second.exception.failure_reason, reason)
                self.assertIs(first.exception.__cause__, original)
                self.assertIs(second.exception.__cause__, first.exception)
                store.eval.assert_called_once_with(READ_CLOCK, 1, CURRENT_CLOCK_KEY)

    def test_mismatched_request_id_becomes_503(self):
        self.reply(200, {"request_id": "different"})
        response = self.client.get("/api/recommendations/")
        self.assertEqual(response.status_code, 503)
        self.assertNotEqual(response.json()["request_id"], "different")

    def test_missing_secret_becomes_503_without_upstream_call(self):
        self.token.side_effect = FileNotFoundError()
        response = self.client.get("/api/recommendations/")
        self.assertEqual(response.status_code, 503)
        self.connect.assert_not_called()


class HomePopularityProxyTests(SimpleTestCase):
    def setUp(self):
        self.guest, self.browser = uuid4(), str(uuid4())
        self.client.cookies[SESSION_COOKIE] = self.browser
        self.enterContext(patch("store.recommendations.guest_id", return_value=self.guest))
        self.enterContext(patch.dict(os.environ, {"REDIS_URL": "redis://fixture"}))
        self.clock = self.enterContext(patch("store.recommendations.read_clock",
            return_value=ReplayClock("replaying", "run-home", datetime(2019, 11, 3, tzinfo=timezone.utc))))
        self.upstream = self.enterContext(patch("store.recommendations.internal_request",
            return_value={"recommendations": ["1"], "items": [{"item_id": "1", "price": 5}],
                          "is_fallback": True, "fallback_reason": "screen_requested_popular"}))
        self.decorate = self.enterContext(patch("store.recommendations._display_cards"))

    def headers(self, screen="home", *, purpose="home_popular", mode="popular"):
        token = recommendation_screen_token(SimpleNamespace(web_session_id=self.browser, GET={}),
                                            self.guest, screen)
        headers = {"HTTP_X_RECOMMENDATION_CONTEXT": token,
                   "HTTP_X_ACTION_CHECKPOINT": json.dumps({"pending": True, "last_action_position": None})}
        if purpose is not None:
            headers["HTTP_X_RECOMMENDATION_PURPOSE"] = purpose
        if mode is not None:
            headers["HTTP_X_RECOMMENDATION_MODE"] = mode
        return headers

    def test_home_popular_forwards_verified_purpose_even_on_clock_timeout(self):
        self.clock.side_effect = ReplayClockUnavailable(failure_reason="redis_timeout")
        response = self.client.get("/api/recommendations/", **self.headers())
        self.assertEqual(response.status_code, 200)
        sent = self.upstream.call_args.args[2]
        self.assertEqual(sent["request_purpose"], "home_popular")
        self.assertEqual(sent["clock_failure_reason"], "redis_timeout")
        self.assertTrue(sent["popular_only"])
        self.assertTrue(sent["pending"])
        self.assertTrue(response.json()["is_fallback"])

    def test_home_popular_filters_items_and_ids_after_display_decoration(self):
        prices = [10.5, 0, -1, None, float("inf"), float("nan"), True, "20"]
        self.upstream.return_value["recommendations"] = [str(i) for i in range(len(prices))]
        def decorate(payload, at):
            payload["items"] = [{"item_id": str(i), "price": price} for i,price in enumerate(prices)]
        self.decorate.side_effect = decorate
        response = self.client.get("/api/recommendations/", **self.headers())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["recommendations"], ["0"])
        self.assertEqual(response.json()["items"], [{"item_id": "0", "price": 10.5}])
        self.assertTrue(response.json()["is_fallback"])
        self.decorate.assert_called_once()

    def test_catalog_popularity_uses_final_category_and_never_fills_with_unrelated_cards(self):
        cards = [
            ("1", "apparel.shoes", "101", 9),
            ("2", "apparel.shoes.keds", "102", 12),
            ("3", "electronics.smartphone", "103", 99),
            ("4", "apparel.shoes", "101", 0),
            ("5", None, "105", 13),
            ("6", "apparel.costume", "106", 8),
        ]
        cases = [
            ({"department": "apparel"}, ["1", "2", "6"]),
            ({"category": "apparel.shoes"}, ["1"]),
            ({"department": "apparel", "category": "apparel.shoes.keds"}, ["2"]),
            ({"department": "other"}, ["5"]),
            ({"category": "105"}, ["5"]),
            ({"category": "furniture.kitchen.chair"}, []),
        ]
        for query, expected in cases:
            with self.subTest(query=query):
                self.upstream.return_value = {
                    "recommendations": [pid for pid, *_ in cards],
                    "items": [{"item_id": pid, "category_code": code, "category_id": cid, "price": price}
                              for pid, code, cid, price in cards],
                }
                headers = self.headers("catalog", purpose=None, mode=None)
                headers["HTTP_X_RECOMMENDATION_CONTEXT"] = recommendation_screen_token(
                    SimpleNamespace(web_session_id=self.browser, GET=query), self.guest, "catalog",
                )
                result = self.client.get("/api/recommendations/", **headers)
                self.assertEqual(result.status_code, 200)
                self.assertTrue(self.upstream.call_args.args[2]["popular_only"])
                self.assertEqual(result.json()["recommendations"], expected)
                self.assertEqual([item["item_id"] for item in result.json()["items"]], expected)

    def test_normal_popular_does_not_gain_purpose_or_price_filter(self):
        self.upstream.return_value["items"][0]["price"] = 0
        response = self.client.get("/api/recommendations/", **self.headers(purpose=None))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["items"][0]["price"], 0)
        self.assertNotIn("request_purpose", self.upstream.call_args.args[2])

    def test_other_screens_unknown_purpose_missing_mode_and_tampered_context_are_rejected(self):
        cases = [(self.headers(screen), 403) for screen in ("catalog", "detail", "cart")]
        cases.extend([(self.headers(mode=None), 403), (self.headers(purpose="unknown"), 400),
                      ({**self.headers(), "HTTP_X_RECOMMENDATION_CONTEXT": "tampered"}, 403),
                      ({"HTTP_X_RECOMMENDATION_PURPOSE": "home_popular", "HTTP_X_RECOMMENDATION_MODE": "popular"}, 403)])
        for headers, expected in cases:
            with self.subTest(expected=expected, headers=headers):
                self.assertEqual(self.client.get("/api/recommendations/", **headers).status_code, expected)
        self.upstream.assert_not_called()
        self.clock.assert_not_called()


class ReplayClockSnapshotTests(SimpleTestCase):
    def setUp(self):
        self.observed_at = datetime(2026, 12, 7, 9, 0, 0, 123456, tzinfo=timezone.utc)
        self.stamp = [str(int(self.observed_at.timestamp())), "123456"]
        self.fields = ["status", "replaying", "replay_run_id", "snapshot-run",
                       "replay_time_utc", "2019-11-03T12:00:00Z"]

    def test_snapshot_time_and_hash_use_one_read_and_remain_cached_for_the_request(self):
        store = Mock()
        store.eval.return_value = [self.stamp, self.fields]
        # Separate reads would observe a different run and a different time.
        store.time.return_value = ["0", "0"]
        store.hgetall.return_value = {"status": "replaying", "replay_run_id": "raced-run"}
        request = SimpleNamespace()

        first = read_clock(request, client=store)
        store.eval.return_value = [[self.stamp[0], "999999"], ["status", "no_replay"]]
        repeated = read_clock(request, client=store)

        self.assertIs(repeated, first)
        self.assertEqual(first.status, "replaying")
        self.assertEqual(first.run_id, "snapshot-run")
        self.assertEqual(first.at, datetime(2019, 11, 3, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(first.observed_at, self.observed_at)
        self.assertEqual(first.scope_observed_at, "2026-12-07T09:00:00.123456Z")
        store.eval.assert_called_once_with(READ_CLOCK, 1, CURRENT_CLOCK_KEY)
        store.time.assert_not_called()
        store.hgetall.assert_not_called()
        store.set.assert_not_called()
        store.hset.assert_not_called()
        store.expire.assert_not_called()

    def test_no_replay_and_empty_hash_keep_redis_observation_time_with_live_server_time(self):
        for fields in ([], ["status", "no_replay", "replay_run_id", "obsolete-run"]):
            with self.subTest(fields=fields):
                store = Mock()
                store.eval.return_value = [self.stamp, fields]
                before = datetime.now(timezone.utc)
                clock = read_clock(SimpleNamespace(), client=store)
                after = datetime.now(timezone.utc)
                self.assertEqual(clock.status, "no_replay")
                self.assertIsNone(clock.run_id)
                self.assertLessEqual(before, clock.at)
                self.assertLessEqual(clock.at, after)
                self.assertEqual(clock.observed_at, self.observed_at)
                self.assertEqual(clock.scope_observed_at, "2026-12-07T09:00:00.123456Z")
                store.eval.assert_called_once_with(READ_CLOCK, 1, CURRENT_CLOCK_KEY)

    @patch.dict(os.environ, SCREEN_BEHAVIOR_SCOPE="live")
    def test_live_scope_uses_redis_time_even_during_background_replay(self):
        for status in ("replaying", "operator_paused", "waiting_daily_batch", "no_replay"):
            with self.subTest(status=status):
                store = Mock()
                store.eval.return_value = [self.stamp, ["status", status, *self.fields[2:]]]
                request = SimpleNamespace()
                clock = read_clock(request, client=store)
                self.assertEqual(clock, ReplayClock("no_replay", None, self.observed_at, self.observed_at))
                self.assertEqual(clock.behavior_topic, "rec_behavior_live")
                self.assertEqual(clock.feedback_topic, "rec_feedback")
                self.assertIs(read_clock(request, client=store), clock)
                store.eval.assert_called_once_with(READ_CLOCK, 1, CURRENT_CLOCK_KEY)

    @patch.dict(os.environ, SCREEN_BEHAVIOR_SCOPE="live")
    def test_live_scope_requires_a_valid_redis_observation(self):
        store = Mock()
        store.eval.side_effect = RedisTimeoutError()
        with self.assertRaises(ReplayClockUnavailable) as error:
            read_clock(SimpleNamespace(), client=store)
        self.assertEqual(error.exception.failure_reason, "redis_timeout")
        store.eval.side_effect = None
        store.eval.return_value = [["0", "1000000"], self.fields]
        with self.assertRaises(ReplayClockUnavailable):
            read_clock(SimpleNamespace(), client=store)

    def test_malformed_snapshots_fail_closed_and_cache_the_failure(self):
        snapshots = (
            None, [], [self.stamp], {"time": self.stamp, "fields": self.fields},
            [[self.stamp[0]], self.fields], [self.stamp, {"status": "no_replay"}],
            [self.stamp, ["status"]], [["bad", "123456"], self.fields],
            [[self.stamp[0], "bad"], self.fields], [[self.stamp[0], "-1"], self.fields],
            [[self.stamp[0], "1000000"], self.fields],
            [["999999999999999999999999999", "0"], self.fields],
            [[None, "0"], self.fields], [self.stamp, [["unhashable"], "value"]],
        )
        for snapshot in snapshots:
            with self.subTest(snapshot=snapshot):
                request = SimpleNamespace()
                store = Mock()
                store.eval.return_value = snapshot
                with self.assertRaises(ReplayClockUnavailable):
                    read_clock(request, client=store)
                with self.assertRaises(ReplayClockUnavailable):
                    read_clock(request, client=store)
                store.eval.assert_called_once_with(READ_CLOCK, 1, CURRENT_CLOCK_KEY)

    def test_direct_clock_fixtures_without_an_observation_remain_supported(self):
        clock = ReplayClock("replaying", "snapshot-run", self.observed_at)
        self.assertIsNone(clock.observed_at)
        self.assertIsNone(clock.scope_observed_at)

    def test_catalog_screen_token_uses_category_or_department_as_category_key(self):
        from django.core import signing
        from .recommendations import _screen_salt, recommendation_screen_token

        guest = uuid4()
        browser = str(uuid4())
        for query, expected_key in (
            ({"department": "computers"}, "computers"),
            ({"department": "computers", "category": "computers.notebook"}, "computers.notebook"),
            ({}, None),
        ):
            with self.subTest(query=query):
                req = SimpleNamespace(web_session_id=browser, GET=query)
                token = recommendation_screen_token(req, guest, "catalog")
                fields = signing.loads(token, salt=_screen_salt(guest, browser))
                self.assertEqual(fields.get("category_key"), expected_key)


@skipUnless(os.environ.get("REPLAY_CLOCK_TEST_REDIS_URL"), "Requires an isolated replay-clock test Redis")
class ReplayClockRedisIntegrationTests(SimpleTestCase):
    def test_real_lua_snapshot_is_read_only_ordered_by_redis_time_and_cached(self):
        url = os.environ["REPLAY_CLOCK_TEST_REDIS_URL"]
        store = Redis.from_url(url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        # DUMP is a binary serialized value, independent of the decoded clock reader.
        binary_store = Redis.from_url(url, decode_responses=False, socket_connect_timeout=2, socket_timeout=2)
        key = f"rec:clock:test:{uuid4()}"
        self.addCleanup(store.close)
        self.addCleanup(binary_store.close)
        self.addCleanup(store.delete, key)
        self.assertFalse(store.exists(key))
        states = (
            ("empty", None),
            ("replaying", {"status": "replaying", "replay_run_id": "isolated-clock-run",
                           "replay_time_utc": "2019-11-03T12:00:00Z"}),
            ("no_replay", {"status": "no_replay"}),
        )
        for state, fields in states:
            with self.subTest(state=state):
                if fields is not None:
                    store.hset(key, mapping=fields)
                before_dump = binary_store.dump(key)
                before_seconds, before_micros = store.time()
                request = SimpleNamespace()
                with patch("store.replay_clock.CURRENT_CLOCK_KEY", key), \
                        patch.object(store, "eval", wraps=store.eval) as evaluate:
                    clock = read_clock(request, client=store)
                    self.assertIs(read_clock(request, client=store), clock)
                    evaluate.assert_called_once_with(READ_CLOCK, 1, key)
                after_seconds, after_micros = store.time()
                before = datetime.fromtimestamp(before_seconds, timezone.utc).replace(microsecond=before_micros)
                after = datetime.fromtimestamp(after_seconds, timezone.utc).replace(microsecond=after_micros)
                self.assertLessEqual(before, clock.observed_at)
                self.assertLessEqual(clock.observed_at, after)
                self.assertEqual(clock.observed_at.tzinfo, timezone.utc)
                self.assertRegex(clock.scope_observed_at, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")
                self.assertEqual(datetime.fromisoformat(clock.scope_observed_at), clock.observed_at)
                self.assertEqual(binary_store.dump(key), before_dump)
                if state == "replaying":
                    self.assertEqual(clock.status, "replaying")
                    self.assertEqual(clock.run_id, "isolated-clock-run")
                    self.assertEqual(clock.at, datetime(2019, 11, 3, 12, 0, tzinfo=timezone.utc))
                    self.assertNotEqual(clock.at, clock.observed_at)
                else:
                    self.assertEqual(clock.status, "no_replay")
                    self.assertIsNone(clock.run_id)
                if state == "empty":
                    self.assertIsNone(before_dump)
                    self.assertFalse(store.exists(key), "reading an absent clock must not create a key")
