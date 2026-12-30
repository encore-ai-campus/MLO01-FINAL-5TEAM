"""End-to-end and unit tests for #185 replay request generator."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import uvicorn

from online_candidates import CandidateInputs
from online_session import interest_item_ids, read_session_inputs
import replay_request_generator as gen
from request_bundle import BundleVersion, RequestBundle


_MAIN_SPEC = importlib.util.spec_from_file_location(
    "recommendation_replay_gen_main", Path(__file__).with_name("main.py"),
)
rec_main = importlib.util.module_from_spec(_MAIN_SPEC)
with patch.object(Path, "read_bytes", return_value=b"replay-test-token"):
    _MAIN_SPEC.loader.exec_module(rec_main)



class RetrainingCaptureTests(unittest.TestCase):
    def test_run_directory_is_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            argv = ["--run-id", "nov-1", "--retraining-root", str(root)]
            args = gen.generator_args(argv)
            self.assertEqual(args.output_jsonl, root / "requests/nov-1/responses.jsonl")
            self.assertEqual(args.summary_output, args.output_jsonl.with_name("summary.json"))
            args.output_jsonl.write_text("saved", encoding="utf8")
            with self.assertRaises(FileExistsError):
                gen.generator_args(argv)
            self.assertEqual(args.output_jsonl.read_text(encoding="utf8"), "saved")

    def test_explicit_output_unchanged(self):
        args = gen.generator_args(["--run-id", "before", "--output-jsonl", "before.jsonl"])
        self.assertEqual(args.output_jsonl, Path("before.jsonl"))
        self.assertIsNone(args.summary_output)


class _InMemoryRedisPipeline:
    def __init__(self, store: "_InMemoryAsyncRedis"):
        self._store = store
        self._ops: list[tuple[str, tuple]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def watch(self, *keys):
        return None

    def multi(self):
        return None

    def hgetall(self, key):
        self._ops.append(("hgetall", (key,)))
        return self

    def info(self, section):
        self._ops.append(("info", (section,)))
        return self

    def lrange(self, key, start, stop):
        self._ops.append(("lrange", (key, start, stop)))
        return self

    def hmget(self, key, *fields):
        self._ops.append(("hmget", (key, fields)))
        return self

    def get(self, key):
        self._ops.append(("get", (key,)))
        return self

    def hget(self, key, field):
        self._ops.append(("hget", (key, field)))
        return self

    async def execute(self):
        out = []
        for op, args in self._ops:
            if op == "info":
                out.append({"run_id": "redis-test"})
            elif op == "hgetall":
                out.append(await self._store.hgetall(args[0]))
            elif op == "lrange":
                out.append(await self._store.lrange(args[0], args[1], args[2]))
            elif op == "hmget":
                out.append(await self._store.hmget(args[0], *args[1]))
            elif op == "get":
                out.append(await self._store.get(args[0]))
            elif op == "hget":
                out.append(await self._store.hget(args[0], args[1]))
        return out


class _InMemoryAsyncRedis:
    """Minimal decode_responses=True async Redis mock exercising real online_features."""

    def __init__(self, *, db: int = 0):
        self.connection_pool = SimpleNamespace(connection_kwargs={"db": db})
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}
        self.strings: dict[str, str] = {}
        self._delayed_current_reads: dict[str, list[dict[str, str]]] = {}

    def pipeline(self, transaction=True):
        return _InMemoryRedisPipeline(self)

    def schedule_delayed_current(self, user_id: str, stale_rows: list[dict[str, str]]) -> None:
        self._delayed_current_reads[f"rec:feat:current_session:{user_id}"] = list(stale_rows)

    async def hgetall(self, key: str) -> dict[str, str]:
        queued = self._delayed_current_reads.get(key)
        if queued:
            return dict(queued.pop(0))
        return dict(self.hashes.get(key, {}))

    async def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    async def hmget(self, key: str, *fields: str) -> list[str | None]:
        row = self.hashes.get(key, {})
        return [row.get(field) for field in fields]

    async def get(self, key: str) -> str | None:
        return self.strings.get(key)

    async def lrange(self, key: str, start: int, stop: int) -> list[str]:
        items = self.lists.get(key, [])
        if stop == -1:
            return list(items[start:])
        return list(items[start:stop + 1])


class _FakeRelationCursor:
    def __init__(self, catalog_rows: dict[int, tuple[str, str, float, datetime]]):
        self.catalog_rows = catalog_rows
        self._mode = ""
        self._last_product = None
        self._wanted: list[int] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self, sql, params=None):
        if "pg_catalog.pg_attribute" in sql:
            self._mode = "attrs"
        elif "FROM catalog.product_history WHERE product_id = %s" in sql:
            self._mode = "anchor"
            self._last_product = int(params[0])
        elif "WITH wanted" in sql:
            self._mode = "catalog"
            self._wanted = [int(x) for x in params[0]]
        else:
            self._mode = "other"

    async def fetchone(self):
        if self._mode == "anchor":
            row = self.catalog_rows.get(self._last_product)
            return (row[0],) if row else None
        return None

    async def fetchall(self):
        if self._mode == "attrs":
            return [("observed_at",), ("source",), ("event_seq",)]
        if self._mode == "catalog":
            rows = []
            for pid, (cat, brand, price, dt) in self.catalog_rows.items():
                if pid in self._wanted or len(rows) < 5:
                    rows.append((pid, cat, brand, price, dt))
            return rows
        return []


class _FakeRelationConn:
    def __init__(self, catalog_rows):
        self.catalog_rows = catalog_rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def transaction(self):
        return self

    def cursor(self):
        return _FakeRelationCursor(self.catalog_rows)


class _FakeRelationPool:
    def __init__(self, catalog_rows):
        self.catalog_rows = catalog_rows

    def connection(self):
        return _FakeRelationConn(self.catalog_rows)


def _make_bundle():
    version = BundleVersion(
        rec_model_version="rec-2026.12.01-1",
        retriever_version="cf-20261101",
        ranker_version="ranker-v1",
        feature_schema_version=1,
        policy_version="p1",
        bundle_key="rec/test/manifest.json",
        bundle_sha256="c" * 64,
    )
    policy = {"candidate_limit": 100, "recommendation_limit": 10}
    return RequestBundle(version=version, assets=SimpleNamespace(policy=policy))


class ReplayRequestGeneratorUnitTests(unittest.TestCase):
    def test_replay_sample_user_matches_reference_examples_and_boundaries(self):
        expected = {
            "1": False,
            "5": True,
            "1055": True,
            "2156": True,
            "299": False,
            "2102": False,
            "512345949": True,
            "512346905": False,
        }
        for uid, flag in expected.items():
            with self.subTest(uid=uid):
                self.assertIs(gen.replay_sample_user(uid, 100), flag)
                self.assertIs(gen.replay_sample_user(int(uid), 100), flag)

        self.assertIs(gen.replay_sample_user("1055", 0), False)
        self.assertIs(gen.replay_sample_user("2102", 1000), True)
        for bad_uid in (None, "", "web-5", -1, True):
            with self.assertRaises(ValueError):
                gen.replay_sample_user(bad_uid, 100)
        for bad_permille in (-1, 1001, True, "100"):
            with self.assertRaises(ValueError):
                gen.replay_sample_user("5", bad_permille)

    def test_parse_clean_event_supports_v2_and_v1_and_filters_non_replay_or_non_view(self):
        v2_view = {
            "schema_version": "2",
            "source": "replay",
            "replay_run_id": "run-185",
            "judge_result": "passed",
            "event_id": "2019-Nov.csv.gz:10",
            "event_type": "view",
            "user_id": "5",
            "product_id": "1004856",
            "occurred_at": "2019-11-05T12:00:00Z",
            "replay_clock_at": "2019-11-05T12:00:01Z",
            "behavior_partition": 0,
            "behavior_offset": 10,
        }
        parsed_v2 = gen.parse_clean_event(v2_view, expected_run_id="run-185")
        self.assertIsNotNone(parsed_v2)
        self.assertEqual(parsed_v2.user_id, "5")
        self.assertEqual(parsed_v2.product_id, 1004856)
        self.assertEqual(parsed_v2.occurred_at, "2019-11-05T12:00:00.000Z")

        v1_view = {
            "run_id": "run-185",
            "status": "accepted",
            "source": "2019-Nov.csv.gz",
            "event_id": "2019-Nov.csv.gz:11",
            "event_type": "view",
            "user_id": 1055,
            "product_id": 1004741,
            "event_time": "2019-11-05T12:00:02+00:00",
            "origin_partition": 1,
            "origin_offset": 22,
        }
        parsed_v1 = gen.parse_clean_event(v1_view, expected_run_id="run-185")
        self.assertIsNotNone(parsed_v1)
        self.assertEqual(parsed_v1.user_id, "1055")
        self.assertEqual(parsed_v1.behavior_partition, 1)
        self.assertEqual(parsed_v1.behavior_offset, 22)

        for skip in (
            {**v2_view, "event_type": "cart"},
            {**v2_view, "event_type": "purchase"},
            {**v2_view, "judge_result": "late"},
            {**v2_view, "judge_result": "duplicate"},
            {**v2_view, "source": "web"},
            {**v2_view, "source": "loadtest"},
            {**v2_view, "replay_run_id": "other-run"},
        ):
            self.assertIsNone(gen.parse_clean_event(skip, expected_run_id="run-185"))

    def test_kafka_sink_forbids_rec_feedback_and_publishes_to_dedicated_topic(self):
        with self.assertRaises(ValueError):
            gen.KafkaRecordSink("127.0.0.1:9092", "rec_feedback")

        sent = []

        class FakeProducer:
            def __init__(self):
                self.flushed = False

            def produce(self, topic, *, key, value, on_delivery):
                sent.append((topic, key, json.loads(value.decode("utf-8"))))
                on_delivery(None, None)

            def poll(self, _timeout):
                return 0

            def flush(self, _timeout):
                self.flushed = True
                return 0

        fake = FakeProducer()
        sink = gen.KafkaRecordSink("127.0.0.1:9092", "rec_replay_recommendations", producer=fake)
        sink.write({"user_id": "5", "event_id": "e1", "recommendations": ["1004741"]})
        sink.close()
        self.assertTrue(fake.flushed)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "rec_replay_recommendations")
        self.assertEqual(sent[0][1], b"5")


class _SnapshotConsumer:
    """Script broker callbacks and records without hiding duplicate submissions."""

    def __init__(self, steps, watermarks):
        self.steps = iter(steps)
        self.watermarks = watermarks
        self.poll_count = 0
        self.assignments = []
        self.paused = []
        self.watermark_reads = []
        self.closed = False

    def subscribe(self, topics, *, on_assign, on_revoke, on_lost):
        self.topics = topics
        self.on_assign = on_assign
        self.on_revoke = on_revoke
        self.on_lost = on_lost

    def assign_numbers(self, numbers):
        self.on_assign(self, [SimpleNamespace(
            topic="rec_behavior_clean", partition=number, offset=-1001,
        ) for number in numbers])

    def revoke(self):
        self.on_revoke(self, [])

    def get_watermark_offsets(self, partition, *, timeout):
        self.watermark_reads.append((partition.partition, timeout))
        return self.watermarks[partition.partition]

    def assign(self, partitions):
        # Callback objects are mutable, so retain their values at assignment time.
        self.assignments.append([(part.partition, part.offset) for part in partitions])

    def pause(self, partitions):
        self.paused.append([part.partition for part in partitions])

    def poll(self, _timeout):
        self.poll_count += 1
        try:
            step = next(self.steps)
        except StopIteration:
            raise AssertionError("Replay snapshot did not stop at its expected end") from None
        return step(self) if callable(step) else step

    def close(self):
        self.closed = True


class ReplayKafkaSnapshotTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def record(partition, offset, event_id=None):
        raw = {"event_id": event_id or f"snapshot:{partition}:{offset}"}
        return SimpleNamespace(
            error=lambda: None, partition=lambda: partition, offset=lambda: offset,
            value=lambda: json.dumps(raw).encode("utf-8"),
        )

    async def run_snapshot(self, consumer):
        generator = SimpleNamespace(submit=AsyncMock())
        self.generator = generator

        def create_consumer(config):
            self.assertFalse(config["enable.auto.commit"])
            self.assertTrue(config["enable.partition.eof"])
            return consumer

        kafka = SimpleNamespace(
            Consumer=create_consumer, KafkaError=SimpleNamespace(_PARTITION_EOF=-191),
            OFFSET_BEGINNING=-2,
            TopicPartition=lambda topic, number: SimpleNamespace(topic=topic, partition=number),
        )
        with patch.dict("sys.modules", {"confluent_kafka": kafka}):
            await asyncio.wait_for(gen._run_from_kafka(
                generator, bootstrap_servers="unused:9092", topic="rec_behavior_clean",
                group_id="snapshot-test", stop_event=asyncio.Event(), stop_at_end=True,
            ), timeout=5)
        self.assertEqual(consumer.topics, ["rec_behavior_clean"])
        return [args.args[0]["event_id"] for args in generator.submit.await_args_list]

    async def test_late_assignment_waits_through_empty_polls_and_reads_all_starting_records(self):
        consumer = _SnapshotConsumer([
            None, None, None, lambda client: client.assign_numbers([0, 1]),
            self.record(0, 3), self.record(1, 7), self.record(0, 4),
        ], {0: (3, 5), 1: (7, 8)})

        submitted = await self.run_snapshot(consumer)

        self.assertEqual(submitted, ["snapshot:0:3", "snapshot:1:7", "snapshot:0:4"])
        self.assertEqual(consumer.poll_count, 7)
        self.assertEqual(consumer.assignments, [[(0, 3), (1, 7)]])
        self.assertEqual(consumer.paused, [[1], [0]])
        self.assertTrue(consumer.closed)

    async def test_empty_partitions_pause_immediately_and_exit_without_submitting(self):
        consumer = _SnapshotConsumer([
            lambda client: client.assign_numbers([0, 1]),
        ], {0: (0, 0), 1: (9, 9)})

        submitted = await self.run_snapshot(consumer)

        self.assertEqual(submitted, [])
        self.generator.submit.assert_not_awaited()
        self.assertEqual(consumer.poll_count, 1)
        self.assertEqual(consumer.assignments, [[(0, 0), (1, 9)]])
        self.assertEqual(consumer.paused, [[0, 1]])
        self.assertTrue(consumer.closed)

    async def test_same_partition_reassignment_resumes_offsets_without_extending_snapshot(self):
        def reassign(client):
            client.watermarks = {0: (2, 8), 1: (10, 15)}
            client.assign_numbers([1, 0])

        consumer = _SnapshotConsumer([
            lambda client: client.assign_numbers([0, 1]),
            self.record(0, 2), self.record(1, 10),
            lambda client: client.revoke(), None, reassign,
            self.record(0, 2),  # A buffered duplicate must not be submitted again.
            self.record(0, 3), self.record(1, 11),
            self.record(1, 12, "appended-after-snapshot"),
            self.record(0, 4),
        ], {0: (2, 5), 1: (10, 12)})

        submitted = await self.run_snapshot(consumer)

        self.assertEqual(submitted, [
            "snapshot:0:2", "snapshot:1:10", "snapshot:0:3", "snapshot:1:11", "snapshot:0:4",
        ])
        self.assertEqual(len(submitted), len(set(submitted)))
        self.assertEqual(consumer.assignments, [[(0, 2), (1, 10)], [(1, 11), (0, 3)]])
        self.assertEqual(consumer.watermark_reads, [(0, 5), (1, 5), (1, 5), (0, 5)])
        self.assertEqual(consumer.paused, [[1], [0]])
        self.assertEqual(consumer.poll_count, 11)
        self.assertTrue(consumer.closed)

    async def test_changed_partition_set_raises_and_closes_consumer(self):
        consumer = _SnapshotConsumer([
            lambda client: client.assign_numbers([0, 1]), self.record(0, 0),
            lambda client: client.revoke(), lambda client: client.assign_numbers([0, 2]),
        ], {0: (0, 2), 1: (0, 2), 2: (0, 2)})

        with self.assertRaisesRegex(RuntimeError, "snapshot partition assignment changed"):
            await self.run_snapshot(consumer)

        self.assertEqual(self.generator.submit.await_count, 1)
        self.assertEqual(self.generator.submit.await_args.args[0]["event_id"], "snapshot:0:0")
        self.assertEqual(consumer.assignments, [[(0, 0), (1, 0)]])
        self.assertEqual(consumer.watermark_reads, [(0, 5), (1, 5)])
        self.assertEqual(consumer.poll_count, 4)
        self.assertTrue(consumer.closed)


class ReplayRequestGeneratorEndToEndTests(unittest.IsolatedAsyncioTestCase):
    async def _start_api_server(self, redis_store, catalog_rows):
        def fake_rank(bundle, snapshot, rows):
            items = [{"item_id": "1004741", "rank": 1, "reason": "최근 관심 상품과 함께 관심받은 상품"}]
            return {
                "rec_model_version": bundle.version.rec_model_version,
                "retriever_version": bundle.version.retriever_version,
                "ranker_version": bundle.version.ranker_version,
                "ranking_mode": "protected_interest_then_lightgbm",
                "items": items,
                "recommendations": ["1004741"],
                "candidate_count": 2,
                "feature_count": 18,
                "feature_revision": snapshot["feature_revision"],
                "feature_as_of_at": snapshot["feature_as_of_at"],
                "feature_read_at": snapshot["feature_read_at"],
                "occurred_at": snapshot["current_events"][-1]["event_time"],
                "session": {"as_of": snapshot["as_of"], "available_at": snapshot["available_at"]},
            }

        @asynccontextmanager
        async def test_lifespan(app):
            app.state.request_bundles = SimpleNamespace(pin=_make_bundle)
            app.state.relation_pool = _FakeRelationPool(catalog_rows)
            app.state.online_stores = {0: redis_store}
            app.state.feature_definition_version = "1"
            app.state.read_session_inputs = read_session_inputs
            app.state.interest_item_ids = interest_item_ids
            app.state.read_candidate_inputs = CandidateInputs()
            app.state.rank_recommendations = fake_rank
            yield

        with patch.object(Path, "read_bytes", return_value=b"replay-test-token"):
            app = rec_main.create_app(lifespan=test_lifespan)

        server_box = {}
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        config = uvicorn.Config(app, log_config=None, access_log=False)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        if not server.started:
            listener.close()
            raise RuntimeError("Test recommendation API failed to start")
        server_box["server"] = server
        server_box["thread"] = thread
        server_box["listener"] = listener
        return app, f"http://127.0.0.1:{port}/internal/recommendations", server_box

    def _stop_server(self, server_box):
        server = server_box["server"]
        server.should_exit = True
        server_box["thread"].join(5)
        server_box["listener"].close()

    def _seed_user_state(self, redis_store, *, run_id, user_id, offset, product_id, occurred_at, clock_at, day_rev):
        redis_store.hashes["rec:redis:recovered"] = {
            "redis_run_id": "redis-test", "checked_at": "2026-12-04T01:02:03Z", "replay_run_id": run_id,
        }
        session_id = f"2019-Nov.csv.gz:{offset}"
        rev = f"{run_id}:0:{offset}"
        redis_store.hashes[f"rec:feat:current_session:{user_id}"] = {
            "session_id": session_id,
            "processed_position": rev,
            "last_accepted_at": occurred_at,
            "purchased": "0",
        }
        redis_store.hashes[f"rec:feat:session:{session_id}"] = {
            "features": json.dumps({
                "session_start_event_id": session_id,
                "last_event_id": session_id,
                "event_count": 1,
            }),
            "as_of": occurred_at,
            "available_at": clock_at,
            "feature_revision": rev,
        }
        redis_store.lists[f"rec:feat:session:{session_id}:recent"] = [str(product_id)]
        redis_store.lists[f"rec:feat:session:{session_id}:events"] = [json.dumps({
            "event_id": session_id,
            "product_id": str(product_id),
            "event_type": "view",
            "occurred_at": occurred_at,
            "event_seq": offset,
            "source": "2019-Nov.csv.gz",
            "user_id": user_id,
            "session_id": session_id,
        })]
        redis_store.hashes[f"rec:feat:user:{user_id}:purchased"] = {
            "items": json.dumps({"9001": "2019-11-01T10:00:00Z"}),
            "last_positions": json.dumps({"0": rev}),
        }
        interest_row = redis_store.hashes.setdefault("rec:feat:interest:v1", {
            "_as_of": "2019-11-04T00:00:00Z",
            "_available_at": "2019-11-04T00:01:00Z",
            "_generation": "gen-1",
        })
        interest_row[user_id] = json.dumps([
            {"product_id": "1004741", "views": 2, "carted": False,
             "event_time_utc": "2019-11-03T10:00:00Z"},
        ])
        redis_store.hashes[f"rec:feat:user:v1:{user_id}"] = {
            "features": json.dumps({"views_30d": 15, "purchases_30d": 1}),
            "as_of": "2019-11-01T00:00:00Z",
            "available_at": "2019-11-01T00:01:00Z",
        }
        day = occurred_at[:10]
        redis_store.hashes[f"rec:feat:user:{user_id}:interest_day:{day}"] = {
            "state": json.dumps({"products": {str(product_id): {session_id: {
                "views": 1, "carted": False, "event_type": "view",
                "event_time_utc": occurred_at, "order": [occurred_at, 0, str(offset)],
            }}}}),
            "revision": str(day_rev),
            "run_id": run_id,
            f"pos:{run_id}:0": str(offset),
        }

    async def test_end_to_end_real_online_features_and_api_records_revisions_and_reconciles(self):
        run_id = "run-185-e2e"
        occurred = "2019-11-05T12:00:00.000Z"
        # Simulate 10x replay clock 15 seconds ahead of event occurred_at.
        clock_at = "2019-11-05T12:00:15.000Z"
        redis_store = _InMemoryAsyncRedis(db=0)
        redis_store.hashes[f"rec:clock:{run_id}"] = {"replay_time_utc": clock_at}
        for pid in ("1004856", "1004741"):
            redis_store.hashes[f"rec:feat:item:v1:{pid}"] = {
                "features": json.dumps({"views_1d": 10, "views_7d": 50}),
                "as_of": "2019-11-01T00:00:00Z",
                "available_at": "2019-11-01T00:01:00Z",
            }

        sampled = [("5", 10, 1004856, 4), ("1055", 11, 1004856, 7), ("2156", 12, 1004856, 9), ("512345949", 13, 1004856, 12)]
        for uid, off, pid, day_rev in sampled:
            self._seed_user_state(
                redis_store, run_id=run_id, user_id=uid, offset=off, product_id=pid,
                occurred_at=occurred, clock_at=clock_at, day_rev=day_rev,
            )
        # Delay Redis visibility for user "5" for the first 2 polls of read_current_session.
        redis_store.schedule_delayed_current("5", [
            {"session_id": "2019-Nov.csv.gz:10", "processed_position": f"{run_id}:0:9",
             "last_accepted_at": occurred, "purchased": "0"},
            {"session_id": "2019-Nov.csv.gz:10", "processed_position": f"{run_id}:0:9",
             "last_accepted_at": occurred, "purchased": "0"},
        ])

        dt = datetime(2019, 11, 5, 11, 59, 0, tzinfo=timezone.utc)
        catalog_rows = {
            1004856: ("electronics.smartphone", "samsung", 500.0, dt),
            1004741: ("electronics.smartphone", "xiaomi", 300.0, dt),
        }
        app, api_url, server_box = await self._start_api_server(redis_store, catalog_rows)
        try:
            with patch.object(rec_main, "read_neighbors_async", return_value={1004856: [(1004741, 0.9)]}) as neighbors_mock, \
                 tempfile.TemporaryDirectory() as tmp:
                # Make read_neighbors_async awaitable.
                async def fake_neighbors(_pool, _bundle, _ids, _req_id):
                    return {1004856: [(1004741, 0.9)]}
                neighbors_mock.side_effect = fake_neighbors

                out_path = Path(tmp) / "replay_records.jsonl"
                client = gen.RecommendationApiClient(api_url, "replay-test-token", timeout_s=5.0)
                sink = gen.JsonlRecordSink(out_path)
                generator = gen.ReplayRequestGenerator(
                    run_id=run_id,
                    api_client=client,
                    sink=sink,
                    redis_client=redis_store,
                    permille=100,
                    max_concurrency=4,
                    redis_wait_timeout_s=1.0,
                    redis_poll_interval_s=0.01,
                )

                events = [
                    {"schema_version": "2", "source": "replay", "replay_run_id": run_id, "judge_result": "passed",
                     "event_id": f"2019-Nov.csv.gz:{off}", "event_type": "view", "user_id": uid,
                     "product_id": str(pid), "occurred_at": occurred, "replay_clock_at": occurred,
                     "behavior_partition": 0, "behavior_offset": off}
                    for uid, off, pid, _ in sampled
                ] + [
                    # Non-sampled users, non-view, late, web: must not trigger API calls.
                    {"schema_version": "2", "source": "replay", "replay_run_id": run_id, "judge_result": "passed",
                     "event_id": "2019-Nov.csv.gz:20", "event_type": "view", "user_id": "1",
                     "product_id": "1004856", "occurred_at": occurred, "behavior_partition": 0, "behavior_offset": 20},
                    {"schema_version": "2", "source": "replay", "replay_run_id": run_id, "judge_result": "passed",
                     "event_id": "2019-Nov.csv.gz:21", "event_type": "view", "user_id": "299",
                     "product_id": "1004856", "occurred_at": occurred, "behavior_partition": 0, "behavior_offset": 21},
                    {"schema_version": "2", "source": "replay", "replay_run_id": run_id, "judge_result": "passed",
                     "event_id": "2019-Nov.csv.gz:22", "event_type": "view", "user_id": "512346905",
                     "product_id": "1004856", "occurred_at": occurred, "behavior_partition": 0, "behavior_offset": 22},
                    {"schema_version": "2", "source": "replay", "replay_run_id": run_id, "judge_result": "passed",
                     "event_id": "2019-Nov.csv.gz:23", "event_type": "cart", "user_id": "5",
                     "product_id": "1004856", "occurred_at": occurred, "behavior_partition": 0, "behavior_offset": 23},
                    {"schema_version": "2", "source": "replay", "replay_run_id": run_id, "judge_result": "late",
                     "event_id": "2019-Nov.csv.gz:24", "event_type": "view", "user_id": "5",
                     "product_id": "1004856", "occurred_at": occurred, "behavior_partition": 0, "behavior_offset": 24},
                    {"schema_version": "2", "source": "web", "replay_run_id": run_id, "judge_result": "passed",
                     "event_id": "web:1", "event_type": "view", "user_id": "5",
                     "product_id": "1004856", "occurred_at": occurred, "behavior_partition": 0, "behavior_offset": 25},
                ]
                for row in events:
                    await generator.submit(row)
                summary = await generator.close(drain_timeout_s=5.0)
                reconciliation = gen.reconcile_records_file(out_path, summary)

                self.assertEqual(summary["sampled_view_events"], 4)
                self.assertEqual(summary["api_calls_attempted"], 4)
                self.assertEqual(summary["personalized_count"], 4)
                self.assertEqual(summary["fallback_count"], 0)
                self.assertEqual(summary["failed_count"], 0)
                self.assertEqual(summary["records_written"], 4)
                self.assertTrue(summary["counts_match"])
                self.assertTrue(reconciliation["reconciled"])
                self.assertEqual(summary["redis_wait_counts"], {"applied": 4})

                rows_by_user = {
                    row["user_id"]: row
                    for row in (json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines())
                }
                for uid, off, _, day_rev in sampled:
                    row = rows_by_user[uid]
                    self.assertEqual(row["replay_run_id"], run_id)
                    self.assertEqual(row["replay_at"], clock_at)
                    self.assertEqual(row["feature_revision"], f"{run_id}:0:{off}")
                    self.assertEqual(row["recent_interest_as_of"], "2019-11-04T00:00:00Z")
                    self.assertEqual(row["user_batch_as_of"], "2019-11-01T00:00:00Z")
                    self.assertEqual(row["popularity_as_of_at"], "2019-11-01T00:00:00Z")
                    self.assertEqual(row["today_interest_revisions"], {"2019-11-05": {"run_id": run_id, "revision": day_rev}})
                    self.assertEqual(row["recommendations"], ["1004741"])
        finally:
            self._stop_server(server_box)

    async def test_graceful_drain_finishes_slow_inflight_requests_and_records_failures_without_dropping(self):
        class SlowAndFailingApiClient:
            def __init__(self):
                self.calls = 0

            async def recommend(self, request_id, payload):
                self.calls += 1
                if payload["user_id"] == "1055":
                    await asyncio.sleep(0.15)
                    return 500, {"detail": "upstream_error"}, "http_500"
                await asyncio.sleep(0.15)
                return 200, {
                    "request_id": request_id,
                    "status": "fallback",
                    "is_fallback": True,
                    "fallback_reason": "bundle_unavailable",
                    "rec_model_version": "pop-20191101T000000Z-r2",
                    "feature_as_of_at": "2019-11-01T00:00:00Z",
                    "recommendations": ["1004856"],
                    "items": [{"product_id": "1004856", "rank": 1}],
                }, None

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "drain_records.jsonl"
            sink = gen.JsonlRecordSink(out_path)
            api_client = SlowAndFailingApiClient()
            generator = gen.ReplayRequestGenerator(
                run_id="run-drain",
                api_client=api_client,
                sink=sink,
                redis_client=None,
                permille=100,
                max_concurrency=4,
            )
            for uid, offset in (("5", 1), ("1055", 2)):
                await generator.submit({
                    "schema_version": "2",
                    "source": "replay",
                    "replay_run_id": "run-drain",
                    "judge_result": "passed",
                    "event_id": f"2019-Nov.csv.gz:{offset}",
                    "event_type": "view",
                    "user_id": uid,
                    "product_id": "1004856",
                    "occurred_at": "2019-11-05T12:00:00Z",
                    "behavior_partition": 0,
                    "behavior_offset": offset,
                })
            # Close immediately while both 0.15s requests are still in flight.
            summary = await generator.close(drain_timeout_s=5.0)
            reconciliation = gen.reconcile_records_file(out_path, summary)

            self.assertEqual(summary["drained_inflight_at_close"], 2)
            self.assertEqual(summary["pending_at_exit"], 0)
            self.assertEqual(summary["sampled_view_events"], 2)
            self.assertEqual(summary["api_calls_attempted"], 2)
            self.assertEqual(summary["records_written"], 2)
            self.assertEqual(summary["fallback_count"], 1)
            self.assertEqual(summary["failed_count"], 1)
            self.assertTrue(summary["counts_match"])
            self.assertFalse(summary["zero_failures"])
            self.assertTrue(reconciliation["reconciled"])
            self.assertEqual(len(summary["failure_samples"]), 1)
            self.assertEqual(summary["failure_samples"][0]["user_id"], "1055")


class ReplayShutdownRepairTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def event(number):
        return {'schema_version': '2', 'source': 'replay', 'replay_run_id': 'repair-run',
                'judge_result': 'passed', 'event_id': f'events.csv:{number}', 'event_type': 'view',
                'user_id': '5', 'product_id': number, 'occurred_at': '2019-11-05T12:00:00Z',
                'behavior_partition': 0, 'behavior_offset': number}

    @staticmethod
    def generator(api, sink):
        return gen.ReplayRequestGenerator(run_id='repair-run', api_client=api, sink=sink,
                                          permille=1000, max_concurrency=4)

    async def test_full_kafka_queue_is_bounded_and_does_not_block_event_loop(self):
        class FullProducer:
            def __init__(self):
                self.flush_calls = 0

            def produce(self, *args, **kwargs):
                raise BufferError('full')

            def poll(self, seconds):
                time.sleep(seconds)

            def flush(self, seconds):
                self.flush_calls += 1
                return 0

        producer = FullProducer()
        sink = gen.KafkaRecordSink('unused', 'replay-records', producer=producer, enqueue_timeout_s=0.09)
        api = SimpleNamespace(recommend=AsyncMock(return_value=(200, {'is_fallback': True}, None)))
        generator = self.generator(api, sink)
        ticks = 0
        stopping = False

        async def heartbeat():
            nonlocal ticks
            while not stopping:
                ticks += 1
                await asyncio.sleep(0.005)

        pulse = asyncio.create_task(heartbeat())
        try:
            await generator.submit(self.event(1))
            with self.assertRaisesRegex(TimeoutError, 'queue remained full'):
                await generator.close(drain_timeout_s=1)
        finally:
            stopping = True
            await pulse
        self.assertGreaterEqual(ticks, 3)
        self.assertEqual(sink.written, 0)
        self.assertEqual(producer.flush_calls, 1)
        self.assertEqual(generator.pending_at_exit, 0)

    async def test_one_failed_request_waits_for_peer_before_closing_sink(self):
        release_peer = asyncio.Event()
        peer_started = asyncio.Event()
        failed = asyncio.Event()

        async def recommend(request_id, payload):
            if payload['current_product_id'] == 1:
                await peer_started.wait()
                failed.set()
                raise OSError('injected API failure')
            peer_started.set()
            await release_peer.wait()
            return 200, {'is_fallback': True}, None

        with tempfile.TemporaryDirectory() as tmp:
            sink = gen.JsonlRecordSink(Path(tmp) / 'records.jsonl')
            generator = self.generator(SimpleNamespace(recommend=recommend), sink)
            await generator.submit(self.event(1))
            await generator.submit(self.event(2))
            await failed.wait()
            closing = asyncio.create_task(generator.close(drain_timeout_s=1))
            await asyncio.sleep(0.02)
            self.assertFalse(sink._handle.closed)
            release_peer.set()
            with self.assertRaisesRegex(OSError, 'injected API failure'):
                await closing
            self.assertTrue(sink._handle.closed)
            self.assertEqual(sink.written, 1)
            self.assertEqual(generator.pending_at_exit, 0)
            self.assertFalse(generator.inflight)

    async def test_failure_that_finished_before_close_is_still_reported(self):
        api = SimpleNamespace(recommend=AsyncMock(side_effect=OSError('early failure')))
        with tempfile.TemporaryDirectory() as tmp:
            sink = gen.JsonlRecordSink(Path(tmp) / 'records.jsonl')
            generator = self.generator(api, sink)
            await generator.submit(self.event(1))
            await asyncio.gather(*list(generator.inflight), return_exceptions=True)
            self.assertFalse(generator.inflight)
            with self.assertRaisesRegex(OSError, 'early failure'):
                await generator.close()
            self.assertTrue(sink._handle.closed)

    async def test_shutdown_timeout_waits_for_native_write_before_sink_close(self):
        entered = threading.Event()
        release = threading.Event()
        operations = []

        class BlockingSink:
            def write(self, record):
                entered.set()
                if not release.wait(1):
                    raise TimeoutError('test did not release writer')
                operations.append('write-finished')

            def close(self):
                operations.append('closed')

        api = SimpleNamespace(recommend=AsyncMock(return_value=(200, {'is_fallback': True}, None)))
        generator = self.generator(api, BlockingSink())
        await generator.submit(self.event(1))
        while not entered.is_set():
            await asyncio.sleep(0.001)
        asyncio.get_running_loop().call_later(0.06, release.set)
        with self.assertRaises(TimeoutError):
            await generator.close(drain_timeout_s=0.01)
        self.assertEqual(operations, ['write-finished', 'closed'])
        self.assertEqual(generator.records_written, 1)
        self.assertEqual(generator.api_calls_http_200, 1)
        self.assertEqual(generator.fallback_count, 1)
        self.assertEqual(generator.personalized_count + generator.fallback_count + generator.failed_count, 1)
        self.assertEqual(generator.pending_at_exit, 0)
        self.assertFalse(generator.inflight)

    async def test_shutdown_timeout_cancels_and_awaits_all_request_peers(self):
        entered = 0
        cancelled = 0
        all_entered = asyncio.Event()

        async def recommend(*args):
            nonlocal entered, cancelled
            entered += 1
            if entered == 2:
                all_entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled += 1

        with tempfile.TemporaryDirectory() as tmp:
            sink = gen.JsonlRecordSink(Path(tmp) / 'records.jsonl')
            generator = self.generator(SimpleNamespace(recommend=recommend), sink)
            await generator.submit(self.event(1))
            await generator.submit(self.event(2))
            await all_entered.wait()
            with self.assertRaises(TimeoutError):
                await generator.close(drain_timeout_s=0.01)
            self.assertEqual(cancelled, 2)
            self.assertEqual(generator.pending_at_exit, 0)
            self.assertTrue(sink._handle.closed)
            self.assertFalse(generator.inflight)
