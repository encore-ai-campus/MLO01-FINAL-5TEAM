"""Opt-in, disposable PostgreSQL failover tests; no shared deployment is used.

Set CONVERSION_TEST_DSN and optionally PG_FAILOVER_HOST_A/B. Put web and
web/recommendation_api on PYTHONPATH. The model and Kafka publisher are test
fixtures; transactions, constraints, TCP connections and HTTP routing are real.
"""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
import psycopg
from psycopg.conninfo import make_conninfo
from psycopg_pool import PoolTimeout

import conversion_predictions as predictions
from conversion_model import conversion_resources
import pg_retry
import screen_state


DDL = Path(__file__).with_name("sql").joinpath("conversion_predictions.sql").read_text(encoding="utf-8")
INPUTS = {"sequence_actions": 1, "same_product_view_run": 1,
          "product_switch_rate": 0.0, "returned_to_product": 0,
          "last_pair": "0->0", "product_pattern": "A"}


def event_body(*, run_id=None):
    event = f"web:{uuid4()}"
    at = "2019-11-04T16:01:20.000Z"
    return {"schema_version": "2", "source": "web", "replay_run_id": run_id,
            "user_id": None, "raw_session_id": f"web-{uuid4()}",
            "session_id": f"web:{uuid4()}", "event_id": event,
            "sequence": 1, "event_type": "view", "occurred_at": at,
            "replay_clock_at": at, "produced_at": at,
            "input_event_id": event, "input_occurred_at": at,
            "input_version": "1", "feature_revision": "verify204:0:1",
            "inputs": dict(INPUTS)}


def fields(body):
    return predictions.request_fields(body, predictions.Event.model_validate(body))


def request(app):
    return SimpleNamespace(app=app, state=SimpleNamespace(request_id=str(uuid4()),
                           started_at=asyncio.get_running_loop().time()))


async def http_post(app, path, body):
    """Exercise FastAPI request parsing/status handling without an HTTP client dependency."""
    payload = json.dumps(body).encode()
    messages = []

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {"type": "http", "http_version": "1.1", "method": "POST",
             "scheme": "http", "path": path, "raw_path": path.encode(),
             "query_string": b"", "root_path": "", "server": ("localhost", 80),
             "client": ("127.0.0.1", 1),
             "headers": [(b"content-type", b"application/json")],
             "state": {"request_id": str(uuid4()),
                       "started_at": asyncio.get_running_loop().time()}}
    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    data = b"".join(item.get("body", b"") for item in messages if item["type"] == "http.response.body")
    return status, json.loads(data)


class RetryPolicyTests(unittest.IsolatedAsyncioTestCase):
    def test_sqlstate_causes_and_permanent_errors(self):
        for state in ("25006", "57P01", "57P02", "57P03", "08000", "08001", "08003", "08004", "08006", "08007"):
            with self.subTest(state=state):
                error = psycopg.errors.lookup(state)("injected")
                wrapped = RuntimeError("wrapped")
                wrapped.__cause__ = error
                self.assertTrue(pg_retry.is_transient(wrapped))
        for error in (psycopg.OperationalError(), psycopg.InterfaceError(), PoolTimeout()):
            self.assertTrue(pg_retry.is_transient(error))
        for state in ("42501", "23505", "42601", "57014", "28P01"):
            with self.subTest(state=state):
                self.assertFalse(pg_retry.is_transient(psycopg.errors.lookup(state)("permanent")))

    async def test_retry_limit_and_nontransient_failure(self):
        retryable = AsyncMock(side_effect=psycopg.OperationalError("injected"))
        with self.assertRaises(psycopg.OperationalError):
            await pg_retry.retry_database(retryable, deadline=asyncio.get_running_loop().time() + 4)
        self.assertEqual(retryable.await_count, 4)
        permanent = AsyncMock(side_effect=psycopg.errors.InsufficientPrivilege("injected"))
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            await pg_retry.retry_database(permanent, deadline=asyncio.get_running_loop().time() + 1)
        self.assertEqual(permanent.await_count, 1)

    async def test_coupon_timeout_is_bounded_without_a_second_claim(self):
        app = FastAPI()
        app.include_router(screen_state.router)
        app.state.request_timeout = 0.05
        request = SimpleNamespace(app=app, state=SimpleNamespace())
        blocked = AsyncMock(side_effect=asyncio.Event().wait)

        async def stalled_claim(*_):
            return await blocked()

        with patch.object(screen_state, "_claim_coupon", stalled_claim):
            with self.assertRaises(screen_state.HTTPException) as error:
                await asyncio.wait_for(screen_state.screen_coupon(request, None), timeout=2)
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(request.state.failure_error, "TimeoutError")
        blocked.assert_awaited_once()

    async def test_expired_and_short_deadlines_stop_new_attempts(self):
        operation = AsyncMock(side_effect=PoolTimeout("injected"))
        before = asyncio.get_running_loop().time()
        with self.assertRaises(TimeoutError):
            await pg_retry.retry_database(operation, deadline=before - 0.01)
        self.assertEqual(operation.await_count, 0)
        with self.assertRaises(TimeoutError):
            await pg_retry.retry_database(operation, deadline=before + 0.05)
        self.assertEqual(operation.await_count, 1)
        self.assertLess(asyncio.get_running_loop().time() - before, 0.5)


@unittest.skipUnless(os.environ.get("CONVERSION_TEST_DSN"), "Requires a disposable CONVERSION_TEST_DSN")
class ConversionPgFailoverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dsn = os.environ["CONVERSION_TEST_DSN"]
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
            await conn.execute(DDL)

    async def application(self, dsn=None, *, min_connections=1):
        app = FastAPI()
        app.include_router(predictions.router)
        app.include_router(screen_state.router)
        # Use the production lifespan's pool configuration, without a Kafka process.
        with patch.dict(os.environ, {"CONVERSION_DATABASE_DSN": dsn or self.dsn,
                                    "KAFKA_BOOTSTRAP_SERVERS": "", "CONVERSION_MODEL_DIR": "",
                                    "CONVERSION_DB_POOL_MIN": str(min_connections),
                                    "CONVERSION_DB_POOL_MAX": str(max(2, min_connections))}):
            resources = conversion_resources(app)
            await resources.__aenter__()
        self.addAsyncCleanup(resources.__aexit__, None, None, None)
        await app.state.conversion_pool.wait(timeout=4)
        scorer = SimpleNamespace(model_format="receipt", artifact_sha256="a" * 64,
                                 predict=lambda inputs: {"purchase_probability": 0.15, "coupon_eligible": True})
        model = SimpleNamespace(version="conversion-204-test", input_version="1",
                                bundle_sha256="b" * 64, scorer=scorer)
        app.state.conversion_models = SimpleNamespace(get=AsyncMock(return_value=model))
        app.state.publish_feedback = AsyncMock()
        app.state.request_timeout = 4.5
        return app

    async def rows(self, body, dsn=None):
        async with await psycopg.AsyncConnection.connect(dsn or self.dsn, autocommit=True) as conn:
            cursor = await conn.execute(
                """SELECT prediction_id, purchase_probability, published_at, coupon_shown,
                          coupon_shown_at FROM conversion.prediction
                    WHERE source = %s AND replay_run_id IS NOT DISTINCT FROM %s AND event_id = %s""",
                (body["source"], body["replay_run_id"], body["event_id"]),
            )
            return await cursor.fetchall()

    @staticmethod
    def lose_next_commit(pool):
        original = pool.connection
        lost = []

        @asynccontextmanager
        async def injected(*args, **kwargs):
            async with original(*args, **kwargs) as conn:
                yield conn
                # The transaction (or autocommit statement) has already committed.
                if not lost:
                    lost.append(conn.info.backend_pid)
                    await conn.close()
                    raise psycopg.OperationalError("injected connection loss after commit")

        return patch.object(pool, "connection", injected), lost

    @unittest.skipUnless(os.environ.get("PG_FAILOVER_HOST_A") and os.environ.get("PG_FAILOVER_HOST_B"),
                         "Requires two isolated PostgreSQL backends")
    async def test_proxy_switch_reconnects_same_runtime_and_http_write_succeeds(self):
        from pg_failover_test_support import SwitchingProxy
        host_a, host_b = os.environ["PG_FAILOVER_HOST_A"], os.environ["PG_FAILOVER_HOST_B"]
        dsn_b = make_conninfo(self.dsn, host=host_b)
        async with await psycopg.AsyncConnection.connect(dsn_b, autocommit=True) as conn:
            await conn.execute(DDL)
        with SwitchingProxy(host_a) as proxy:
            app = await self.application(make_conninfo(self.dsn, host="127.0.0.1", port=proxy.port))
            pool = app.state.conversion_pool
            status_a, _ = await http_post(app, "/internal/conversion-predictions", event_body())
            self.assertEqual(status_a, 200)
            proxy.switch(host_b)
            body = event_body()
            status_b, result = await http_post(app, "/internal/conversion-predictions", body)
            self.assertEqual(status_b, 200, result)
            self.assertIs(app.state.conversion_pool, pool)
            self.assertEqual(len(await self.rows(body, dsn_b)), 1)
            self.assertEqual(await self.rows(body), [])
            self.assertIn((host_a, 5432), proxy.accepted)
            self.assertIn((host_b, 5432), proxy.accepted)
            await pool.close()

    async def test_two_read_only_transactions_retry_with_fresh_connections(self):
        app, body = await self.application(), event_body()
        original = predictions.stored
        backend_ids = []

        async def read_only(cursor, data):
            backend_ids.append(cursor.connection.info.backend_pid)
            if len(backend_ids) <= 2:
                await cursor.execute("SET TRANSACTION READ ONLY")
            return await original(cursor, data)

        with patch.object(predictions, "stored", read_only):
            status, result = await http_post(app, "/internal/conversion-predictions", body)
        self.assertEqual(status, 200, result)
        self.assertEqual(len(backend_ids), 3)
        self.assertEqual(len(set(backend_ids)), 3)
        self.assertEqual(len(await self.rows(body)), 1)

    async def test_two_terminated_backends_retry_and_commit_once(self):
        app, body = await self.application(), event_body()
        original, backend_ids = predictions.stored, []

        async def disconnected(cursor, data):
            backend_ids.append(cursor.connection.info.backend_pid)
            if len(backend_ids) <= 2:
                async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as admin:
                    await admin.execute("SELECT pg_terminate_backend(%s)", (backend_ids[-1],))
            return await original(cursor, data)

        with patch.object(predictions, "stored", disconnected):
            status, result = await http_post(app, "/internal/conversion-predictions", body)
        self.assertEqual(status, 200, result)
        self.assertEqual(len(backend_ids), 3)
        self.assertEqual(len(set(backend_ids)), 3)
        self.assertEqual(len(await self.rows(body)), 1)

    async def test_commit_loss_and_concurrent_replays_preserve_original_prediction(self):
        for run_id in (None, f"verify204-{uuid4()}"):
            with self.subTest(run_id_is_null=run_id is None):
                app, body = await self.application(), event_body(run_id=run_id)
                scorer = app.state.conversion_models.get.return_value.scorer
                scorer.predict = MagicMock(wraps=scorer.predict)
                fault, lost = self.lose_next_commit(app.state.conversion_pool)
                with fault:
                    status, first = await http_post(app, "/internal/conversion-predictions", body)
                self.assertEqual(status, 200, first)
                self.assertEqual(len(lost), 1)
                replies = await asyncio.gather(*(http_post(app, "/internal/conversion-predictions", body)
                                                 for _ in range(3)))
                self.assertTrue(all(status == 200 and row["prediction_id"] == first["prediction_id"]
                                    and row["purchase_probability"] == first["purchase_probability"]
                                    for status, row in replies))
                stored = await self.rows(body)
                self.assertEqual(len(stored), 1)
                self.assertEqual(stored[0][0:2], (first["prediction_id"], 0.15))
                self.assertEqual(app.state.conversion_models.get.await_count, 1)
                scorer.predict.assert_called_once()
                self.assertEqual(app.state.publish_feedback.await_count, 1)

    async def test_recovery_skips_live_delivery_then_retries_same_id_on_failure(self):
        app, body = await self.application(), event_body()
        live = app.state.publish_feedback
        recovery = AsyncMock()

        async def fail_during_send(*args):
            # The prediction is durable, but this sender has not received ACK.
            stored = await self.rows(body)
            self.assertEqual(len(stored), 1)
            self.assertIsNone(stored[0][2])
            await predictions.recover_feedback(app.state.conversion_pool, recovery, min_age_seconds=0)
            recovery.assert_not_awaited()
            raise OSError("simulated failed delivery")

        live.side_effect = fail_during_send
        status, _ = await http_post(app, "/internal/conversion-predictions", body)
        self.assertEqual(status, 503)
        self.assertIsNone((await self.rows(body))[0][2])
        await predictions.recover_feedback(app.state.conversion_pool, recovery, min_age_seconds=0)
        recovery.assert_awaited_once_with(*live.await_args.args)
        status, result = await http_post(app, "/internal/conversion-predictions", body)
        self.assertEqual(status, 200)
        self.assertEqual(result['prediction_id'], recovery.await_args.args[2]['log_id'])
        self.assertIsNotNone((await self.rows(body))[0][2])
        live.assert_awaited_once()

    async def test_published_marker_retries_without_republishing_feedback(self):
        # Warm one connection per marker attempt before the HTTP deadline.
        # Replacing the two discarded sessions may take longer than the request.
        app, body = await self.application(min_connections=3), event_body()
        original, states = psycopg.AsyncCursor.execute, []
        sessions = []

        async def marker_error(cursor, query, *args, **kwargs):
            if query == predictions._PUBLISHED:
                sessions.append(cursor.connection)
            try:
                if query == predictions._PUBLISHED and len(sessions) <= 2:
                    # The delivery transaction already holds a row lock here.
                    # Raise the server's read-only SQLSTATE at the marker write.
                    await original(cursor, "DO $$ BEGIN RAISE SQLSTATE '25006'; END $$")
                return await original(cursor, query, *args, **kwargs)
            except psycopg.Error as error:
                states.append(error.sqlstate)
                raise

        with patch.object(psycopg.AsyncCursor, "execute", marker_error):
            status, result = await http_post(app, "/internal/conversion-predictions", body)
        self.assertEqual(status, 200, result)
        self.assertEqual(len(sessions), 3)
        self.assertEqual(len({id(conn) for conn in sessions}), 3)
        self.assertTrue(all(conn.closed for conn in sessions[:2]))
        self.assertEqual(states, ["25006", "25006"])
        self.assertEqual(app.state.publish_feedback.await_count, 1)
        stored = await self.rows(body)
        self.assertEqual(len(stored), 1)
        self.assertIsNotNone(stored[0][2])

    async def coupon(self, *, min_connections=1):
        app, body = await self.application(min_connections=min_connections), event_body()
        result = await predictions.save(request(app), fields(body), body["inputs"])
        query = {"raw_session_id": body["raw_session_id"], "pending": False,
                 "last_action_position": {"run_id": None, "partition": 0, "offset": 1},
                 "replay_status": "no_replay", "replay_run_id": None,
                 "replay_at": body["occurred_at"], "expected_session_id": body["session_id"],
                 "expected_writer_run_id": "verify204"}
        state = {"status": "applied", "can_check_coupon": True,
                 "session_id": body["session_id"], "writer_run_id": "verify204", "redis_run_id": "redis-205"}
        return app, body, result, query, state

    async def test_coupon_read_only_retry_and_only_one_http_claim(self):
        # Warm one session per attempt before starting the HTTP deadline. Two
        # read-only sessions must be discarded even if pool refill is slow.
        app, body, prediction, query, state = await self.coupon(min_connections=3)
        # This test checks session replacement and a single claim. The separate
        # timeout test covers the deadline, independently of CI database latency.
        app.state.request_timeout = 10.0
        original = psycopg.AsyncConnection.execute
        sessions = []

        async def read_only(conn, sql, *args, **kwargs):
            if "SET coupon_shown = TRUE" in sql:
                sessions.append(conn)
                if len(sessions) <= 2:
                    await original(conn, "SET TRANSACTION READ ONLY")
            return await original(conn, sql, *args, **kwargs)

        with patch.object(screen_state, "_state", AsyncMock(return_value=state)) as check_state:
            with patch.object(psycopg.AsyncConnection, "execute", read_only):
                status, result = await http_post(app, "/internal/screen/coupon", query)
            repeated_status, repeated = await http_post(app, "/internal/screen/coupon", query)
        self.assertEqual((status, repeated_status), (200, 200))
        self.assertEqual(result["prediction_id"], prediction["prediction_id"])
        self.assertIsNone(repeated["prediction_id"])
        self.assertEqual(len(sessions), 3)
        self.assertEqual(len({id(conn) for conn in sessions}), 3)
        self.assertTrue(all(conn.closed for conn in sessions[:2]))
        # Every attempt rechecks after acquiring the DB; successful claims also recheck before commit.
        self.assertEqual(check_state.await_count, 10)
        stored = await self.rows(body)
        self.assertEqual(len(stored), 1)
        self.assertTrue(stored[0][3])
        self.assertIsNotNone(stored[0][4])

    async def test_coupon_recovery_or_purchase_change_rolls_back_autocommit_update(self):
        for changed in ({"status": "unavailable", "can_check_coupon": False},
                        {"redis_run_id": "redis-after-restart"}, {"can_check_coupon": False}):
            with self.subTest(changed=changed):
                app, body, prediction, query, state = await self.coupon()
                async with app.state.conversion_pool.connection() as conn:
                    self.assertTrue(conn.autocommit)
                checks = AsyncMock(side_effect=[state, state, {**state, **changed}])
                with patch.object(screen_state, '_state', checks):
                    status, result = await http_post(app, '/internal/screen/coupon', query)
                self.assertEqual(status, 200, result)
                self.assertEqual(result['status'], 'unavailable')
                self.assertIsNone(result['prediction_id'])
                stored = (await self.rows(body))[0]
                self.assertIsNone(stored[3])
                self.assertIsNone(stored[4])
                # A failed Redis fence must leave the original claim available after recovery.
                with patch.object(screen_state, '_state', AsyncMock(return_value=state)):
                    status, recovered = await http_post(app, '/internal/screen/coupon', query)
                self.assertEqual(status, 200)
                self.assertEqual(recovered['prediction_id'], prediction['prediction_id'])

    async def test_coupon_deadline_during_final_redis_check_rolls_back_update(self):
        app, body, _, query, state = await self.coupon()
        # Allow the real pool check and SQL to finish before blocking the final Redis check.
        app.state.request_timeout = 1
        calls = 0

        async def redis_check(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 3:
                await asyncio.Event().wait()
            return state

        with patch.object(screen_state, '_state', redis_check):
            status, _ = await http_post(app, '/internal/screen/coupon', query)
        self.assertEqual(status, 503)
        self.assertEqual(calls, 3)
        stored = (await self.rows(body))[0]
        self.assertIsNone(stored[3])
        self.assertIsNone(stored[4])

    async def test_coupon_commit_loss_does_not_issue_coupon_twice(self):
        app, body, _, query, state = await self.coupon()
        fault, lost = self.lose_next_commit(app.state.conversion_pool)
        with patch.object(screen_state, "_state", AsyncMock(return_value=state)):
            with fault:
                status, result = await http_post(app, "/internal/screen/coupon", query)
            repeated_status, repeated = await http_post(app, "/internal/screen/coupon", query)
        self.assertEqual((status, repeated_status), (200, 200))
        self.assertEqual(len(lost), 1)
        # Current API is at-most-once: an acknowledged DB claim can lose its HTTP ID.
        self.assertIsNone(result["prediction_id"])
        self.assertIsNone(repeated["prediction_id"])
        stored = await self.rows(body)
        self.assertEqual(len(stored), 1)
        self.assertTrue(stored[0][3])

    async def test_coupon_deadline_cancels_sql_and_returns_503(self):
        app, body, _, query, state = await self.coupon()
        app.state.request_timeout = 0.05
        original = psycopg.AsyncConnection.execute

        async def slow(conn, sql, *args, **kwargs):
            if "SET coupon_shown = TRUE" in sql:
                await original(conn, "SELECT pg_sleep(2)")
            return await original(conn, sql, *args, **kwargs)

        before = asyncio.get_running_loop().time()
        with patch.object(screen_state, "_state", AsyncMock(return_value=state)), \
                patch.object(psycopg.AsyncConnection, "execute", slow):
            status, _ = await http_post(app, "/internal/screen/coupon", query)
        self.assertEqual(status, 503)
        self.assertLess(asyncio.get_running_loop().time() - before, 0.75)
        self.assertIsNone((await self.rows(body))[0][3])
        async with app.state.conversion_pool.connection(timeout=1) as conn:
            await conn.execute("SELECT 1")

    async def test_database_retry_keeps_model_snapshot_and_next_request_uses_new_model(self):
        app = await self.application()
        first = await app.state.conversion_models.get()
        second = SimpleNamespace(**{**vars(first), 'version': 'conversion-new'})
        app.state.conversion_models.get = AsyncMock(side_effect=[first, second])
        pool = app.state.conversion_pool
        original_connection = pool.connection
        attempts = 0

        @asynccontextmanager
        async def fail_before_first_commit(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            async with original_connection(*args, **kwargs) as conn:
                if attempts == 1:
                    async with conn.transaction():
                        yield conn
                        raise psycopg.OperationalError('injected before transaction commit')
                else:
                    yield conn

        body = event_body()
        with patch.object(pool, 'connection', fail_before_first_commit):
            original = await predictions.save(request(app), fields(body), body['inputs'])
        self.assertEqual(original['conversion_model_version'], first.version)
        app.state.conversion_models.get.assert_awaited_once()
        self.assertEqual(len(await self.rows(body)), 1)
        newer_body = event_body()
        newer = await predictions.save(request(app), fields(newer_body), newer_body['inputs'])
        self.assertEqual(newer['conversion_model_version'], second.version)
        # A duplicate must not even access a failed/unavailable model loader.
        app.state.conversion_models.get = AsyncMock(side_effect=OSError('loader unavailable'))
        duplicate = await predictions.save(request(app), fields(body), body['inputs'])
        self.assertEqual(duplicate, original)
        app.state.conversion_models.get.assert_not_awaited()
        self.assertEqual(len(await self.rows(body)), 1)

    async def test_poison_feedback_does_not_starve_rows_beyond_one_batch(self):
        from datetime import datetime, timedelta, timezone
        from confluent_kafka import KafkaError, KafkaException

        app = await self.application()
        ids = []
        for _ in range(22):
            body = event_body()
            result = await predictions.save(request(app), fields(body), body['inputs'])
            ids.append(result['prediction_id'])
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
            for index, prediction_id in enumerate(ids):
                await conn.execute(
                    'UPDATE conversion.prediction SET published_at=NULL, created_at=%s WHERE prediction_id=%s',
                    (datetime(2000, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=index), prediction_id))
        bad = set(ids[:-1])
        tried = []

        async def publish(topic, key, message):
            tried.append(message['prediction_id'])
            if message['prediction_id'] in bad:
                raise KafkaException(KafkaError(KafkaError.MSG_SIZE_TOO_LARGE))

        progress = predictions.FeedbackRecoveryProgress()
        for _ in range(5):
            await predictions.recover_feedback(app.state.conversion_pool, publish, limit=5, progress=progress)
        self.assertIn(ids[-1], tried)
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
            cursor = await conn.execute(
                'SELECT prediction_id, published_at FROM conversion.prediction WHERE prediction_id=ANY(%s)', (ids,))
            published = dict(await cursor.fetchall())
        self.assertIsNotNone(published[ids[-1]])
        self.assertTrue(all(published[prediction_id] is None for prediction_id in bad))
        # Failed rows remain available to a restarted recovery worker.
        await predictions.recover_feedback(app.state.conversion_pool, AsyncMock(), limit=22)
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
            cursor = await conn.execute(
                'SELECT count(*) FROM conversion.prediction WHERE prediction_id=ANY(%s) AND published_at IS NULL', (ids,))
            self.assertEqual((await cursor.fetchone())[0], 0)

    async def test_exhausted_predictions_return_503_without_rows(self):
        app, body = await self.application(), event_body()
        fault = AsyncMock(side_effect=psycopg.OperationalError("injected unavailable primary"))
        with patch.object(predictions, "_save_prediction", fault):
            status, _ = await http_post(app, "/internal/conversion-predictions", body)
        self.assertEqual(status, 503)
        self.assertEqual(fault.await_count, 4)
        self.assertEqual(await self.rows(body), [])

    async def test_write_pool_rejects_read_only_session_despite_dsn_any(self):
        app = FastAPI()
        read_only_dsn = make_conninfo(
            self.dsn, target_session_attrs="any",
            options="-c default_transaction_read_only=on",
        )
        with patch.dict(os.environ, {"CONVERSION_DATABASE_DSN": read_only_dsn,
                                    "KAFKA_BOOTSTRAP_SERVERS": "", "CONVERSION_MODEL_DIR": "",
                                    "CONVERSION_DB_POOL_MIN": "1", "CONVERSION_DB_POOL_MAX": "2"}), \
                self.assertLogs("psycopg.pool", level="WARNING") as warnings:
            async with conversion_resources(app):
                self.assertIsNotNone(app.state.conversion_pool)
                with self.assertRaises(PoolTimeout):
                    async with app.state.conversion_pool.connection(timeout=0.35):
                        self.fail("A read-only session must not enter the prediction write pool")
        self.assertIn("session is read-only", "\n".join(warnings.output))
        print("read-write connection gate: rejected read-only session despite DSN target_session_attrs=any")
