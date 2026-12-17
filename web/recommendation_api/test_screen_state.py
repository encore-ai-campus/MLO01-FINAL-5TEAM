from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException
from psycopg import Error as DatabaseError
from psycopg.errors import UniqueViolation
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError

import conversion_predictions as cp
import screen_state


class _FakeCouponViolation(UniqueViolation):
    def __init__(self, constraint_name):
        super().__init__(f"duplicate key value violates unique constraint {constraint_name}")
        self._constraint = constraint_name

    @property
    def diag(self):
        return SimpleNamespace(constraint_name=self._constraint)


class ScreenStateAndPredictionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(
            screen_state, "check_redis_recovery_ready", AsyncMock(return_value="redis-test"),
        ))

    def _query(self, *, pending=False, offset=5, replay_status="replaying", run_id="run-183", replay_at="2019-11-03T14:20:00Z"):
        return screen_state.ScreenQuery(
            raw_session_id="web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
            pending=pending,
            last_action_position=None if offset is None else screen_state.ScreenPosition(
                run_id=run_id, partition=0, offset=offset,
            ),
            replay_status=replay_status,
            replay_run_id=run_id,
            replay_at=replay_at,
        )

    def _request(self, store, *, pool=None):
        return SimpleNamespace(
            state=SimpleNamespace(request_id="req-screen-183"),
            app=SimpleNamespace(state=SimpleNamespace(online_stores={0: store}, conversion_pool=pool)),
        )

    async def test_state_boundaries_pending_30min_session_and_explicit_zero_purchased(self):
        store = AsyncMock()
        req = self._request(store)

        # pending=False and last_action_position=None -> no_session
        no_pos = self._query(pending=False, offset=None)
        self.assertEqual(await screen_state._state(req, no_pos), {
            "status": "no_session", "session_id": None, "writer_run_id": None, "can_check_coupon": False,
        })

        # offset < ack.offset -> pending
        with patch.object(screen_state, "read_current_session", AsyncMock(return_value={
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-183", "partition": 0, "offset": 4},
            "last_accepted_at": "2019-11-03T14:15:00Z",
            "purchased": False,
        })):
            res_pending = await screen_state._state(req, self._query(offset=5))
        self.assertEqual(res_pending, {
            "status": "pending", "session_id": "web:s1", "writer_run_id": "run-183", "can_check_coupon": False,
        })

        # Exact 30 minutes is still same session (applied), > 30 minutes is expired (no_session)
        at_30 = (datetime(2019, 11, 3, 14, 20, 0, tzinfo=timezone.utc) - timedelta(minutes=30)).isoformat()
        over_30 = (datetime(2019, 11, 3, 14, 20, 0, tzinfo=timezone.utc) - timedelta(minutes=30, seconds=1)).isoformat()
        with patch.object(screen_state, "read_current_session", AsyncMock(return_value={
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-183", "partition": 0, "offset": 5},
            "last_accepted_at": at_30,
            "purchased": False,
        })):
            store.hmget = AsyncMock(return_value=["web:s1", "run-183:0:5", "0"])
            res_exact = await screen_state._state(req, self._query(offset=5))
        self.assertEqual(res_exact, {
            "status": "applied", "session_id": "web:s1", "writer_run_id": "run-183", "can_check_coupon": True,
        })

        # Missing purchased field (hmget returns None) must NOT grant can_check_coupon
        with patch.object(screen_state, "read_current_session", AsyncMock(return_value={
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-183", "partition": 0, "offset": 5},
            "last_accepted_at": at_30,
            "purchased": False,
        })):
            store.hmget = AsyncMock(return_value=["web:s1", "run-183:0:5", None])
            res_missing = await screen_state._state(req, self._query(offset=5))
        self.assertIs(res_missing["can_check_coupon"], False)

        # Purchased=1 -> applied but can_check_coupon=False
        with patch.object(screen_state, "read_current_session", AsyncMock(return_value={
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-183", "partition": 0, "offset": 5},
            "last_accepted_at": at_30,
            "purchased": True,
        })):
            res_bought = await screen_state._state(req, self._query(offset=5))
        self.assertEqual(res_bought, {
            "status": "applied", "session_id": "web:s1", "writer_run_id": "run-183", "can_check_coupon": False,
        })

        # > 30 minutes -> no_session
        with patch.object(screen_state, "read_current_session", AsyncMock(return_value={
            "session_id": "web:s1",
            "processed_position": {"run_id": "run-183", "partition": 0, "offset": 5},
            "last_accepted_at": over_30,
            "purchased": False,
        })):
            res_expired = await screen_state._state(req, self._query(offset=5))
        self.assertEqual(res_expired["status"], "no_session")

    async def test_missing_session_or_unprocessed_old_position_cannot_skip_reflection(self):
        store = AsyncMock()
        request = self._request(store)
        query = self._query(offset=5, replay_at="2019-11-03T15:20:01Z")
        with patch.object(screen_state, "read_current_session", AsyncMock(return_value=None)):
            missing = await screen_state._state(request, query)
        self.assertEqual(missing, {
            "status": "pending", "session_id": None, "writer_run_id": None,
            "can_check_coupon": False, "reason": "session_missing",
        })
        current = {"session_id": "web:s1", "processed_position": {
            "run_id": "run-183", "partition": 0, "offset": 4},
            "last_accepted_at": "2019-11-03T14:20:00Z", "purchased": False}
        with patch.object(screen_state, "read_current_session", AsyncMock(return_value=current)):
            behind = await screen_state._state(request, query)
            current["processed_position"]["offset"] = 5
            expired = await screen_state._state(request, query)
            query.last_purchase_position = screen_state.ScreenPosition(run_id="run-183", partition=0, offset=6)
            purchase_pending = await screen_state._state(request, query)
        for row in (behind, purchase_pending):
            self.assertEqual(row, {
                "status": "pending", "session_id": None, "writer_run_id": None, "can_check_coupon": False,
            })
        self.assertEqual(expired, {
            "status": "no_session", "session_id": None, "writer_run_id": None, "can_check_coupon": False,
        })
        store.hmget.assert_not_awaited()

    async def test_purchase_checkpoint_allows_new_session_after_31_replay_minutes(self):
        store = AsyncMock()
        request = self._request(store)
        query = self._query(offset=5, replay_at="2019-11-03T14:00:00Z")
        query.last_purchase_position = screen_state.ScreenPosition(run_id="run-183", partition=0, offset=5)
        current = {"session_id": "purchased-session", "processed_position": {"run_id": "run-183", "partition": 0, "offset": 5},
                   "last_accepted_at": "2019-11-03T14:00:00Z", "purchased": True}
        with patch.object(screen_state, "read_current_session", AsyncMock(side_effect=lambda *a, **k: current)):
            bought = await screen_state._state(request, query)
            self.assertFalse(bought["can_check_coupon"])
            # Logical replay time advances by 31 minutes without waiting for the marker TTL.
            current.update(session_id="new-session", last_accepted_at="2019-11-03T14:31:00Z", purchased=False)
            current["processed_position"]["offset"] = 6
            query.replay_at = datetime(2019, 11, 3, 14, 31, tzinfo=timezone.utc)
            query.last_action_position.offset = 6
            store.hmget.return_value = ["new-session", "run-183:0:6", "0"]
            new_session = await screen_state._state(request, query)
            self.assertEqual(new_session["session_id"], "new-session")
            self.assertTrue(new_session["can_check_coupon"])
            # A restored old purchase checkpoint is safe only after the current position passes it.
            current["processed_position"]["offset"] = 4
            query.last_action_position.offset = 4
            store.hmget.return_value = ["new-session", "run-183:0:4", "0"]
            self.assertEqual((await screen_state._state(request, query))["status"], "pending")
            current["processed_position"].update(offset=6, partition=1)
            query.last_action_position.partition = 1
            self.assertEqual((await screen_state._state(request, query))["status"], "pending")
            current["processed_position"]["partition"] = 0
            query.last_action_position.partition = 0
            query.pending = True
            self.assertEqual((await screen_state._state(request, query))["status"], "pending")
            query.pending = False
            store.hmget.return_value = ["new-session", "run-183:0:6", None]
            self.assertFalse((await screen_state._state(request, query))["can_check_coupon"])
            query.last_purchase_position.run_id = "different-run"
            self.assertEqual((await screen_state._state(request, query))["status"], "unavailable")

    async def test_screen_coupon_claims_once_guards_mismatch_and_handles_db_error(self):
        cquery = screen_state.CouponQuery(
            raw_session_id="web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
            pending=False,
            last_action_position=screen_state.ScreenPosition(run_id="run-183", partition=0, offset=5),
            replay_status="replaying",
            replay_run_id="run-183",
            replay_at="2019-11-03T14:20:00Z",
            expected_session_id="web:s1",
            expected_writer_run_id="run-183",
        )
        cur = AsyncMock()
        cur.fetchone = AsyncMock(side_effect=[("pred-uuid-1",), None])
        db = AsyncMock()
        db.execute = AsyncMock(return_value=cur)
        transaction = MagicMock()
        transaction.__aenter__ = AsyncMock()
        transaction.__aexit__ = AsyncMock(return_value=False)
        db.transaction = MagicMock(return_value=transaction)

        @asynccontextmanager
        async def fake_conn():
            yield db

        pool = SimpleNamespace(connection=fake_conn)
        req = self._request(AsyncMock(), pool=pool)
        authorized = {"status": "applied", "session_id": "web:s1", "writer_run_id": "run-183",
                      "can_check_coupon": True, "redis_run_id": "redis-test"}

        with patch.object(screen_state, "_state", AsyncMock(return_value=authorized)):
            first = await screen_state.screen_coupon(req, cquery)
            second = await screen_state.screen_coupon(req, cquery)
        self.assertEqual(first, {"request_id": "req-screen-183", "prediction_id": "pred-uuid-1"})
        self.assertEqual(second, {"request_id": "req-screen-183", "prediction_id": None})
        self.assertEqual(db.execute.await_count, 2)

        # Mismatched expected_session_id or can_check_coupon=False skips DB altogether
        db.execute.reset_mock()
        with patch.object(screen_state, "_state", AsyncMock(return_value={**authorized, "session_id": "web:other"})):
            mismatch = await screen_state.screen_coupon(req, cquery)
        self.assertIsNone(mismatch["prediction_id"])
        db.execute.assert_not_called()

        # DB failure -> 503
        @asynccontextmanager
        async def failing_conn():
            raise DatabaseError("db down")
            yield  # pragma: no cover

        req_fail = self._request(AsyncMock(), pool=SimpleNamespace(connection=failing_conn))
        with patch.object(screen_state, "_state", AsyncMock(return_value=authorized)):
            with self.assertRaises(HTTPException) as exc:
                await screen_state.screen_coupon(req_fail, cquery)
        self.assertEqual(exc.exception.status_code, 503)

    def _coupon_recovery_fixture(self, *, when, change):
        status = {"identity": "redis-before", "error": None, "purchased": False,
                  "shown": False, "commits": 0, "rollbacks": 0}
        query = screen_state.CouponQuery(**self._query().model_dump(),
                                        expected_session_id="web:s1", expected_writer_run_id="run-183")
        store = AsyncMock()
        store.hmget = AsyncMock(side_effect=lambda *args: ["web:s1", "run-183:0:5",
                                                          "1" if status['purchased'] else "0"])

        async def recovery(*args, **kwargs):
            if status['error'] is not None:
                raise status['error']
            return status['identity']

        self.enterContext(patch.object(screen_state, 'check_redis_recovery_ready', recovery))
        self.enterContext(patch.object(screen_state, 'read_current_session', AsyncMock(side_effect=lambda *a, **k: {
            "session_id": "web:s1", "processed_position": {"run_id": "run-183", "partition": 0, "offset": 5},
            "last_accepted_at": "2019-11-03T14:15:00Z", "purchased": status['purchased'],
        })))

        @asynccontextmanager
        async def transaction():
            before = status['shown']
            try:
                yield
            except BaseException:
                status['shown'] = before
                status['rollbacks'] += 1
                raise
            else:
                status['commits'] += 1

        async def update(*args):
            status['shown'] = True
            if when == 'sql':
                change(status)
            return SimpleNamespace(fetchone=AsyncMock(return_value=('prediction-205',)))

        db = SimpleNamespace(transaction=transaction, execute=AsyncMock(side_effect=update))

        @asynccontextmanager
        async def connection():
            if when == 'pool':
                change(status)
            yield db

        request = self._request(store, pool=SimpleNamespace(connection=connection))
        return request, query, db, status

    async def test_coupon_rechecks_recovery_after_waiting_for_database_connection(self):
        request, query, db, status = self._coupon_recovery_fixture(
            when='pool', change=lambda state: state.update(error=screen_state.RedisNotReadyError('marker missing')),
        )
        result = await screen_state.screen_coupon(request, query)
        self.assertEqual(result['status'], 'unavailable')
        self.assertIsNone(result['prediction_id'])
        db.execute.assert_not_awaited()
        self.assertFalse(status['shown'])
        self.assertEqual(status['commits'], 0)

    async def test_coupon_rolls_back_if_redis_marker_transport_or_identity_changes_during_sql(self):
        changes = [
            lambda state: state.update(error=screen_state.RedisNotReadyError('marker missing')),
            lambda state: state.update(error=RedisConnectionError('disconnected')),
            lambda state: state.update(error=RedisTimeoutError('read timed out')),
            lambda state: state.update(identity='redis-after'),
        ]
        for change in changes:
            with self.subTest(change=change):
                request, query, db, status = self._coupon_recovery_fixture(when='sql', change=change)
                result = await screen_state.screen_coupon(request, query)
                self.assertEqual(result['status'], 'unavailable')
                self.assertIsNone(result['prediction_id'])
                db.execute.assert_awaited_once()
                self.assertFalse(status['shown'])
                self.assertEqual((status['commits'], status['rollbacks']), (0, 1))

    async def test_coupon_rolls_back_if_a_purchase_is_observed_during_sql(self):
        request, query, db, status = self._coupon_recovery_fixture(
            when='sql', change=lambda state: state.update(purchased=True),
        )
        result = await screen_state.screen_coupon(request, query)
        self.assertEqual(result['status'], 'unavailable')
        self.assertIsNone(result['prediction_id'])
        self.assertFalse(status['shown'])
        self.assertEqual((status['commits'], status['rollbacks']), (0, 1))

    async def test_coupon_disconnected_before_processing_does_not_claim(self):
        request, query, db, status = self._coupon_recovery_fixture(when="none", change=lambda _: None)
        request.is_disconnected = AsyncMock(return_value=True)
        with self.assertRaises(HTTPException) as caught:
            await screen_state.screen_coupon(request, query)
        self.assertEqual(caught.exception.status_code, 499)
        db.execute.assert_not_awaited()
        self.assertFalse(status["shown"])

    async def test_coupon_disconnect_after_sql_rolls_back_shown_marker(self):
        request, query, db, status = self._coupon_recovery_fixture(
            when="sql", change=lambda state: state.update(disconnected=True),
        )
        request.is_disconnected = AsyncMock(side_effect=lambda: status.get("disconnected", False))
        with self.assertRaises(HTTPException) as caught:
            await screen_state.screen_coupon(request, query)
        self.assertEqual(caught.exception.status_code, 499)
        db.execute.assert_awaited_once()
        self.assertFalse(status["shown"])
        self.assertEqual((status["commits"], status["rollbacks"]), (0, 1))

    async def test_coupon_connected_client_keeps_single_commit(self):
        request, query, db, status = self._coupon_recovery_fixture(when="none", change=lambda _: None)
        request.is_disconnected = AsyncMock(return_value=False)
        result = await screen_state.screen_coupon(request, query)
        self.assertEqual(result["prediction_id"], "prediction-205")
        self.assertTrue(status["shown"])
        self.assertEqual((status["commits"], status["rollbacks"]), (1, 0))
        self.assertEqual(request.is_disconnected.await_count, 2)

    async def test_conversion_save_reuses_duplicate_counts_conflict_and_keeps_row_on_coupon_constraint(self):
        event_id = f"web:{uuid4()}"
        session_id = f"web:{uuid4()}"
        body = {
            "schema_version": "2",
            "source": "web",
            "replay_run_id": "run-183",
            "user_id": "web-7",
            "raw_session_id": f"web-{uuid4()}",
            "session_id": session_id,
            "event_id": event_id,
            "sequence": 1,
            "event_type": "cart",
            "occurred_at": "2019-11-03T14:20:11.386Z",
            "replay_clock_at": "2019-11-03T14:20:11.386Z",
            "produced_at": "2026-12-01T06:00:00.123Z",
            "input_event_id": event_id,
            "input_occurred_at": "2019-11-03T14:20:11.386Z",
            "input_version": "conv-input-v1",
            "feature_revision": "run-183:0:4",
            "inputs": {name: 0.0 for name in cp.FEATURES},
        }
        event = cp.Event.model_validate(body)
        fields = cp.request_fields(body, event)

        # Case 1: first insert is coupon_eligible=True, but _CLAIM hits predictions_one_coupon_per_session
        # Only inner savepoint rolls back; prediction row is still saved and returned as status="ok".
        seen_sql = []
        publish1 = AsyncMock()
        cursor1 = AsyncMock()
        cursor1.fetchone = AsyncMock(side_effect=[None, {"prediction_id": "row-inserted"}, (None,)])

        async def exec1(sql, params=None):
            seen_sql.append((sql, params))
            if "SET coupon_claimed_at" in sql:
                raise _FakeCouponViolation("predictions_one_coupon_per_session")
            if "SET published_at" in sql:
                publish1.assert_awaited_once()

        cursor1.execute = AsyncMock(side_effect=exec1)

        @asynccontextmanager
        async def fake_tx():
            yield

        @asynccontextmanager
        async def fake_cursor1(**kwargs):
            yield cursor1

        conn1 = SimpleNamespace(transaction=fake_tx, cursor=fake_cursor1)

        @asynccontextmanager
        async def fake_conn1():
            yield conn1

        scorer = SimpleNamespace(
            model_format="lightgbm",
            artifact_sha256="sha-model",
            predict=MagicMock(return_value={"purchase_probability": 0.45, "coupon_eligible": True}),
        )
        model = SimpleNamespace(version="conversion-2026.12.01-1", input_version="conv-input-v1", scorer=scorer)
        req1 = SimpleNamespace(
            state=SimpleNamespace(request_id="req-c1"),
            app=SimpleNamespace(
                state=SimpleNamespace(
                    conversion_pool=SimpleNamespace(connection=fake_conn1),
                    conversion_models=SimpleNamespace(get=AsyncMock(return_value=model)),
                    conversion_conflicts_total=0,
                    publish_feedback=publish1,
                )
            ),
        )
        res1 = await cp.save(req1, fields, body["inputs"])
        self.assertEqual(res1["status"], "ok")
        self.assertTrue(res1["coupon_eligible"])
        inserted_id = res1["prediction_id"]
        self.assertEqual(seen_sql[1][1]["prediction_id"], inserted_id)
        self.assertEqual(seen_sql[2][1], (inserted_id,))
        publish1.assert_awaited_once()
        topic, key, message = publish1.await_args.args
        self.assertEqual((topic, key), ("rec_feedback", body["raw_session_id"]))
        self.assertEqual(message["prediction_id"], inserted_id)
        self.assertFalse(message["coupon_shown"])
        self.assertIsNone(message["coupon_shown_at"])
        self.assertEqual(message["input_event_id"], event_id)
        self.assertEqual(message["input_occurred_at"], body["input_occurred_at"])
        self.assertEqual(len(seen_sql), 5)
        self.assertIn("FOR UPDATE", seen_sql[3][0])
        self.assertEqual(seen_sql[3][1], (inserted_id,))
        self.assertEqual(seen_sql[4], (cp._PUBLISHED, (inserted_id,)))

        # Case 2: duplicate retransmission reuses original row; differing inputs increment conversion_conflicts_total
        previous_row = {
            **fields,  # SELECT returns the complete original event envelope.
            "prediction_id": inserted_id,
            "status": "ok",
            "reason": None,
            "purchase_probability": 0.45,
            "coupon_eligible": True,
            "conversion_model_version": "conversion-2026.12.01-1",
            "feature_revision": "run-183:0:4",
            "model_format": "lightgbm",
            "model_artifact_sha256": "sha-model",
            "model_bundle_sha256": None,
            "coupon_rule_version": "coupon-v1",
            "label_version": "purchase-label-v3",
            "inputs": {**body["inputs"], "sequence_actions": 99.0},
            "input_version": "conv-input-v1",
            "user_id": body["user_id"],
            "session_id": session_id,
            "occurred_at": fields["occurred_at"],
            "coupon_shown": False,
            "coupon_shown_at": None,
            "published_at": datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc),
        }
        publish2 = AsyncMock()
        cursor2 = AsyncMock()
        cursor2.fetchone = AsyncMock(return_value=previous_row)
        cursor2.execute = AsyncMock()

        @asynccontextmanager
        async def fake_cursor2(**kwargs):
            yield cursor2

        conn2 = SimpleNamespace(transaction=fake_tx, cursor=fake_cursor2)

        @asynccontextmanager
        async def fake_conn2():
            yield conn2

        req2 = SimpleNamespace(
            state=SimpleNamespace(request_id="req-c2"),
            app=SimpleNamespace(
                state=SimpleNamespace(
                    conversion_pool=SimpleNamespace(connection=fake_conn2),
                    conversion_models=SimpleNamespace(get=AsyncMock(side_effect=AssertionError("should not score"))),
                    conversion_conflicts_total=0,
                    publish_feedback=publish2,
                )
            ),
        )
        res2 = await cp.save(req2, fields, body["inputs"])
        self.assertEqual(res2["prediction_id"], inserted_id)
        self.assertEqual(req2.app.state.conversion_conflicts_total, 1)
        req2.app.state.conversion_models.get.assert_not_awaited()
        scorer.predict.assert_called_once()
        publish2.assert_not_awaited()
        cursor2.execute.assert_awaited_once()
