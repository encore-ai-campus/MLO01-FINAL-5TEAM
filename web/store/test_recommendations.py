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


@override_settings(RECOMMENDATION_API_HOST="recommendation-api:8000", REC_REQUEST_TIMEOUT_S=4.5)
class RecommendationProxyTests(SimpleTestCase):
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
