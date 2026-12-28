import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from threading import Lock
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from confluent_kafka import KafkaError, KafkaException
from fastapi import HTTPException, Request, Response

import conversion_predictions as cp
from main import RecommendationInput


class PredictionFeedbackTests(unittest.IsolatedAsyncioTestCase):
    def _sample_body(self, *, source="web"):
        event_id = f"web:{uuid4()}" if source == "web" else "r1:1"
        session_id = f"web:{uuid4()}" if source == "web" else "r1:1"
        raw = f"web-{uuid4()}" if source == "web" else None
        user_id = "web-7" if source == "web" else "42"
        return {
            "schema_version": "2",
            "source": source,
            "replay_run_id": "run-181",
            "user_id": user_id,
            "raw_session_id": raw,
            "session_id": session_id,
            "event_id": event_id,
            "sequence": 1,
            "event_type": "view",
            "occurred_at": "2019-11-03T14:20:11.386Z",
            "replay_clock_at": "2019-11-03T14:20:11.386Z",
            "produced_at": "2026-12-01T06:00:00.123Z",
            "input_event_id": event_id,
            "input_occurred_at": "2019-11-03T14:20:11.386Z",
            "input_version": "conv-input-v1",
            "feature_revision": "run-181:0:4",
            "inputs": {name: 0.0 for name in cp.FEATURES},
        }

    def test_feedback_message_and_key_for_web_and_replay(self):
        pred_id = uuid4()
        row = {
            "prediction_id": pred_id,
            "source": "web",
            "replay_run_id": "run-181",
            "user_id": None,
            "raw_session_id": "web-3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
            "session_id": "web:3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
            "event_id": "web:3f2b8c1e-9a4d-4c7e-8b1f-2d6e5a9c0b47",
            "sequence": 1,
            "event_type": "view",
            "occurred_at": datetime(2019, 11, 3, 14, 20, 11, 386000, tzinfo=timezone.utc),
            "replay_clock_at": datetime(2019, 11, 3, 14, 20, 11, 386000, tzinfo=timezone.utc),
            "produced_at": datetime(2026, 12, 1, 6, 0, 0, 123000, tzinfo=timezone.utc),
            "input_version": "conv-input-v1",
            "feature_revision": "run-181:0:4",
            "inputs": {"sequence_actions": 1},
            "status": "ok",
            "reason": None,
            "purchase_probability": 0.1329937,
            "coupon_eligible": True,
            "conversion_model_version": "conversion-2026.12.01-1",
            "model_format": "lightgbm",
            "model_artifact_sha256": "abc123",
            "model_bundle_sha256": None,
            "coupon_rule_version": "coupon-v1",
            "label_version": "purchase-label-v3",
        }
        self.assertEqual(cp.feedback_key(row), row["raw_session_id"])
        msg = cp.feedback_message(row)
        self.assertEqual(msg["schema_version"], "2")
        self.assertEqual(msg["log_id"], str(pred_id))
        self.assertEqual(msg["prediction_id"], str(pred_id))
        self.assertEqual(msg["log_type"], "prediction")
        self.assertIsNone(msg["request_id"])
        self.assertEqual(msg["session_id"], row["session_id"])
        self.assertEqual(msg["raw_session_id"], row["raw_session_id"])
        self.assertEqual(msg["feature_revision"], "run-181:0:4")
        self.assertEqual(msg["conversion_model_version"], "conversion-2026.12.01-1")
        self.assertEqual(msg["occurred_at"], "2019-11-03T14:20:11.386Z")
        self.assertEqual(msg["produced_at"], "2026-12-01T06:00:00.123Z")

        replay_row = {**row, "source": "replay", "user_id": "42", "raw_session_id": None}
        self.assertEqual(cp.feedback_key(replay_row), "42")

    async def test_save_publishes_prediction_after_commit_and_skips_test_source(self):
        for source, expect_publish in (("web", True), ("test", False)):
            with self.subTest(source=source):
                body = self._sample_body(source=source)
                event = cp.Event.model_validate(body)
                fields = cp.request_fields(body, event)

                cursor = AsyncMock()
                cursor.fetchone = AsyncMock(side_effect=[None, {"prediction_id": uuid4()}, (None,)])
                cursor.execute = AsyncMock()

                @asynccontextmanager
                async def fake_tx():
                    yield

                @asynccontextmanager
                async def fake_cursor(**kwargs):
                    yield cursor

                conn = SimpleNamespace(transaction=fake_tx, cursor=fake_cursor)

                @asynccontextmanager
                async def fake_conn():
                    yield conn

                scorer = SimpleNamespace(
                    model_format="lightgbm",
                    artifact_sha256="sha-model",
                    predict=MagicMock(return_value={"purchase_probability": 0.13, "coupon_eligible": False}),
                )
                model = SimpleNamespace(version="conversion-2026.12.01-1", input_version="conv-input-v1", scorer=scorer)
                publish_mock = AsyncMock()
                request = SimpleNamespace(
                    state=SimpleNamespace(request_id="req-pred"),
                    app=SimpleNamespace(
                        state=SimpleNamespace(
                            conversion_pool=SimpleNamespace(connection=fake_conn),
                            conversion_models=SimpleNamespace(get=AsyncMock(return_value=model)),
                            conversion_conflicts_total=0,
                            publish_feedback=publish_mock,
                        )
                    ),
                )

                result = await cp.save(request, fields, body["inputs"])
                self.assertEqual(result["status"], "ok")
                if expect_publish:
                    publish_mock.assert_awaited_once()
                    topic, key, msg = publish_mock.await_args.args
                    self.assertEqual(topic, "rec_feedback")
                    self.assertEqual(key, body["raw_session_id"])
                    self.assertEqual(msg["log_type"], "prediction")
                    self.assertEqual(msg["log_id"], str(result["prediction_id"]))
                    self.assertEqual(msg["feature_revision"], "run-181:0:4")
                else:
                    publish_mock.assert_not_called()

    async def test_create_kafka_feedback_publisher_uses_acks_all_and_raises_on_delivery_error(self):
        produced = []
        created_configs = []

        class FakeProducer:
            def __init__(self, cfg):
                created_configs.append(cfg)
                self._callbacks = []
                self.fail_err = None

            def produce(self, topic, *, key, value, on_delivery):
                produced.append((topic, key.decode("utf-8"), json.loads(value.decode("utf-8"))))
                self._callbacks.append(on_delivery)

            def flush(self, timeout):
                for cb in self._callbacks:
                    cb(self.fail_err, None)
                self._callbacks.clear()
                return 0

        holder = {}

        def factory(cfg):
            inst = FakeProducer(cfg)
            holder["inst"] = inst
            return inst

        publish = cp.create_kafka_feedback_publisher("kafka:9092", producer_cls=factory)
        self.assertEqual(created_configs[0]["bootstrap.servers"], "kafka:9092")
        self.assertEqual(created_configs[0]["acks"], "all")
        self.assertIs(created_configs[0]["enable.idempotence"], True)

        await publish("rec_feedback", "web-key-1", {"log_id": "p1", "log_type": "prediction"})
        self.assertEqual(produced, [("rec_feedback", "web-key-1", {"log_id": "p1", "log_type": "prediction"})])

        holder["inst"].fail_err = "BROKER_NOT_AVAILABLE"
        with self.assertRaises(OSError):
            await publish("rec_feedback", "web-key-1", {"log_id": "p2", "log_type": "prediction"})

    async def test_create_kafka_feedback_publisher_poll_completes_concurrently_without_flush(self):
        produced = []
        created_configs = []

        class AsyncPollFakeProducer:
            def __init__(self, cfg):
                created_configs.append(cfg)
                self._lock = Lock()
                self._pending = []
                self.flush_calls = 0
                self.fail_ids = set()

            def produce(self, topic, *, key, value, on_delivery):
                payload = json.loads(value.decode("utf-8"))
                with self._lock:
                    produced.append((topic, key.decode("utf-8"), payload))
                    self._pending.append((payload.get("log_id"), on_delivery))

            def poll(self, timeout):
                time.sleep(min(timeout, 0.01))
                with self._lock:
                    ready = list(self._pending)
                    self._pending.clear()
                for log_id, cb in ready:
                    err = "BROKER_NOT_AVAILABLE" if log_id in self.fail_ids else None
                    cb(err, None)
                return len(ready)

            def flush(self, timeout):
                self.flush_calls += 1
                return 0

        holder = {}

        def factory(cfg):
            inst = AsyncPollFakeProducer(cfg)
            holder["inst"] = inst
            return inst

        publish = cp.create_kafka_feedback_publisher("kafka:9092", producer_cls=factory)
        self.assertEqual(created_configs[0]["linger.ms"], 5)

        await asyncio.gather(*(
            publish("rec_feedback", f"web-key-{i}", {"log_id": f"p-{i}", "log_type": "prediction"})
            for i in range(10)
        ))
        self.assertEqual(len(produced), 10)
        self.assertEqual(holder["inst"].flush_calls, 0)

        holder["inst"].fail_ids.add("p-err")
        with self.assertRaises(OSError):
            await publish("rec_feedback", "web-key-err", {"log_id": "p-err", "log_type": "prediction"})

    async def test_direct_kafka_rejection_uses_retryable_publisher_error(self):
        class RejectingProducer:
            def __init__(self, config):
                pass

            def produce(self, *args, **kwargs):
                raise KafkaException(KafkaError(KafkaError.MSG_SIZE_TOO_LARGE))

            def flush(self, timeout):
                return 0

        publish = cp.create_kafka_feedback_publisher('unused:9092', producer_cls=RejectingProducer)
        with self.assertRaises(OSError) as result:
            await publish('rec_feedback', 'session', {'log_id': 'oversized'})
        self.assertIsInstance(result.exception.__cause__, KafkaException)

    async def test_recovery_loop_survives_direct_kafka_exception(self):
        retry_seen = asyncio.Event()
        attempts = 0
        real_sleep = asyncio.sleep

        async def recover(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise KafkaException(KafkaError(KafkaError.MSG_SIZE_TOO_LARGE))
            retry_seen.set()
            return 0

        async def quick_sleep(_seconds):
            await real_sleep(0.001)

        with patch.object(cp, 'recover_feedback', recover), patch.object(cp.asyncio, 'sleep', quick_sleep):
            task = asyncio.create_task(cp.feedback_recovery(None, None))
            try:
                await asyncio.wait_for(retry_seen.wait(), timeout=1)
                self.assertFalse(task.done())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertGreaterEqual(attempts, 2)

    async def test_body_read_consumes_the_request_deadline(self):
        body_finished = False

        async def receive():
            nonlocal body_finished
            await asyncio.sleep(0.2)
            body_finished = True
            return {'type': 'http.request', 'body': b'{}', 'more_body': False}

        scope = {'type': 'http', 'method': 'POST', 'path': '/', 'headers': [],
                 'state': {'started_at': asyncio.get_running_loop().time() - 4.97}}
        request = Request(scope, receive)
        with patch.object(cp, 'save', new_callable=AsyncMock) as save:
            with self.assertRaises(HTTPException) as result:
                await asyncio.wait_for(cp.predict_conversion(request, Response()), timeout=1)
            self.assertEqual(result.exception.status_code, 503)
            self.assertFalse(body_finished)
            save.assert_not_awaited()

    def test_recommendation_input_accepts_replay_clock_at_alias(self):
        parsed = RecommendationInput.model_validate({
            "replay_status": "replaying",
            "replay_run_id": "run-181",
            "replay_clock_at": "2019-11-03T14:20:11.386Z",
        })
        self.assertEqual(parsed.replay_at.isoformat(), "2019-11-03T14:20:11.386000+00:00")


    async def test_recovery_retries_old_failure_while_new_rows_keep_arriving(self):
        now = [datetime(2026, 12, 8, tzinfo=timezone.utc)]
        rows = [
            {'prediction_id': 'old-failure', 'created_at': now[0] - timedelta(seconds=20), 'published_at': None},
            {'prediction_id': 'old-ready', 'created_at': now[0] - timedelta(seconds=10), 'published_at': None},
        ]
        attempts = []
        selected = None

        async def execute(sql, params):
            nonlocal selected
            if sql == cp._PUBLISHED:
                next(row for row in rows if row['prediction_id'] == params[0])['published_at'] = now[0]
                return
            self.assertIn('FOR UPDATE SKIP LOCKED', sql)
            cutoff, *after = params
            eligible = [row for row in rows if row['published_at'] is None and row['created_at'] <= cutoff
                        and (not after or (row['created_at'], row['prediction_id']) > tuple(after))]
            eligible.sort(key=lambda row: (row['created_at'], row['prediction_id']))
            selected = eligible[0] if eligible else None

        async def fetchone():
            return selected

        cursor = SimpleNamespace(execute=execute, fetchone=fetchone)

        @asynccontextmanager
        async def transaction():
            yield

        @asynccontextmanager
        async def open_cursor(**kwargs):
            yield cursor

        @asynccontextmanager
        async def connection(pool):
            yield SimpleNamespace(transaction=transaction, cursor=open_cursor)

        async def publish(topic, key, message):
            self.assertEqual(topic, 'rec_feedback')
            self.assertEqual(key, message['prediction_id'])
            attempts.append(message['prediction_id'])
            if attempts == ['old-failure']:
                raise OSError('temporary Kafka failure')

        progress = cp.FeedbackRecoveryProgress()
        with patch.object(cp, 'database_connection', connection), \
                patch.object(cp, 'feedback_key', lambda row: row['prediction_id']), \
                patch.object(cp, 'feedback_message', lambda row: dict(row)), \
                patch.object(cp, 'datetime') as clock:
            clock.now.side_effect = lambda _timezone: now[0]
            self.assertEqual(await cp.recover_feedback(None, publish, min_age_seconds=0, limit=1, progress=progress), 0)
            self.assertIsNone(rows[0]['published_at'])
            for number in range(1, 5):
                now[0] += timedelta(seconds=1)
                rows.append({'prediction_id': f'new-{number}', 'created_at': now[0], 'published_at': None})
                await cp.recover_feedback(None, publish, min_age_seconds=0, limit=1, progress=progress)

        self.assertEqual(attempts[:3], ['old-failure', 'old-ready', 'old-failure'])
        self.assertIsNotNone(rows[0]['published_at'])
        self.assertEqual(len(rows), 6)  # Failed and not-yet-visited rows stay in the durable queue.
        self.assertIsNone(next(row for row in rows if row['prediction_id'] == 'new-4')['published_at'])
