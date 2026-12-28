"""NFR-32..34. Run in a disposable network with run_compatibility.ps1.

Real HTTP and production validators. Storage for model/list files, recommendation
session inputs and neighbor reads are fixtures. Never point at shared brokers.
"""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import replace
from hashlib import sha256
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from botocore.exceptions import ClientError
from confluent_kafka import Consumer, Producer, TopicPartition
import psycopg
import uvicorn

from conversion_request_worker import ConversionApiClient, ConversionRequestWorker, parse_args
from fallback_popularity import FallbackPopularity
from online_ranking import rank_recommendations
from test_conversion_bundle import ConversionS3Fixture
from test_fallback_popularity import row
from test_paired_selection import PairedRefreshFixture, encoded
import test_recommendation_input_parity as parity
from test_redis_failover import api


@asynccontextmanager
async def empty_lifespan(app):
    yield


@asynccontextmanager
async def serve(app):
    """Run the actual FastAPI routes on a private ephemeral port."""
    with socket.socket() as sock:
        # The pre-bound socket can otherwise delay small response bodies on keep-alive.
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.bind(('127.0.0.1', 0))
        errors = []

        async def checked(scope, receive, send):
            try:
                await app(scope, receive, send)
            except Exception as exc:
                errors.append(exc)
                raise

        server = uvicorn.Server(uvicorn.Config(checked, log_level='warning', access_log=False))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(20):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError('API startup failed')
                    await asyncio.sleep(0.02)
            yield sock.getsockname()[1]
        finally:
            server.should_exit = True
            await task
        if errors:
            raise errors[0]


def post_json(conn, endpoint, body):
    conn.request('POST', '/internal/' + endpoint, encoded(body), {
        'Authorization': 'Bearer ' + api.internal_token.decode(),
        'Content-Type': 'application/json', 'X-Request-ID': str(uuid4()),
    })
    response = conn.getresponse()
    return response.status, json.loads(response.read())


async def post(port, endpoint, body):
    def send():
        conn = HTTPConnection('127.0.0.1', port, timeout=10)
        try:
            return post_json(conn, endpoint, body)
        finally:
            conn.close()
    return await asyncio.to_thread(send)


class ObjectStore:
    """Only the object I/O boundary of the publisher is replaced."""
    def __init__(self):
        self.files = {}

    def get_object(self, *, Bucket, Key):
        if Key not in self.files:
            raise ClientError({'ResponseMetadata': {'HTTPStatusCode': 404}}, 'GetObject')
        return {'Body': BytesIO(self.files[Key]), 'ETag': sha256(self.files[Key]).hexdigest()}

    def put_object(self, *, Bucket, Key, Body, ContentType, IfNoneMatch=None, IfMatch=None):
        if IfNoneMatch == '*' and Key in self.files:
            raise AssertionError('Unexpected overwrite')
        if IfMatch and IfMatch != sha256(self.files[Key]).hexdigest():
            raise AssertionError('Stale manifest')
        self.files[Key] = Body


class FallbackCompatibility(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(os.getenv('COMPAT_TEST_LOCAL'), 'Requires data-pipeline on PYTHONPATH')
    async def test_publish_reject_retain_and_cold_start(self):
        from data09.publish_fallback_popularity import publish

        store = ObjectStore()
        cutoff = '2019-11-02T00:00:00Z'
        run = 'compat'
        good = dict(format_version=2, list_version='pop-20191102T000000Z-r1',
                    replay_run_id=run, publish_request_id='daily', data_cutoff_at=cutoff,
                    generated_at=cutoff, window_days=7, overall=[row(31, 1), row(32, 2)], by_category={})
        legacy = dict(good, format_version=1, list_version='pop-20191102T000000Z-r2',
                      overall=[row(99, 1)])
        body = encoded(good)
        self.assertEqual(publish(store, 'local', body, sha256(body).hexdigest().encode()), 'published')
        files = store.files
        original = files.copy()
        raw = encoded(legacy)
        digest = sha256(raw).hexdigest()
        with self.assertRaisesRegex(ValueError, 'format version'):
            publish(store, 'local', raw, digest.encode())
        self.assertEqual(files, original)

        with patch.dict(os.environ, {'KAFKA_BOOTSTRAP_SERVERS': '', 'CONVERSION_DATABASE_DSN': ''}):
            app = api.create_app(empty_lifespan)
            async with serve(app) as port:
                async def popular():
                    status, result = await post(port, 'recommendations', {
                        'popular_only': True, 'replay_run_id': run, 'replay_at': cutoff})
                    self.assertEqual(status, 200)
                    self.assertTrue(result['is_fallback'])
                    self.assertTrue(result['recommendations'])
                    return result['rec_model_version'], result['recommendations']

                base = await popular()
                cache = app.state.fallback
                self.assertTrue(cache.refresh(files.__getitem__, run, cutoff))
                current = (good['list_version'], ['31', '32'])
                self.assertEqual(await popular(), current)
                # Bypass publication to test the reader independently, with valid hashes.
                manifest_key = f'fallback/{run}/manifest.json'
                manifest = json.loads(files[manifest_key])
                key = f"fallback/{run}/{legacy['list_version']}/popular.json"
                files[key], files[key + '.sha256'] = raw, digest.encode()
                manifest['versions'].append(dict(key=key, sha256=digest, data_cutoff_at=cutoff,
                                                 list_version=legacy['list_version']))
                files[manifest_key] = encoded(manifest)
                self.assertFalse(cache.refresh(files.__getitem__, run, cutoff))
                self.assertEqual(await popular(), current)
                app.state.fallback = FallbackPopularity.from_image()
                self.assertFalse(app.state.fallback.refresh(files.__getitem__, run, cutoff))
                self.assertEqual(await popular(), base)
                print('T-CMP-02 retained', current, 'cold', base[0], 'cards', len(base[1]))


class RecommendationCompatibility(PairedRefreshFixture, unittest.IsolatedAsyncioTestCase):
    async def test_feature_mismatch_keeps_personalized_response(self):
        _, _, relations, snapshot = parity.RecommendationInputParityTests().fixture()
        self.publish('rec-A', 'keep_rules')

        @asynccontextmanager
        async def resources(app):
            state = app.state
            state.request_bundles = self.registry
            state.relation_pool = object()
            state.read_session_inputs = AsyncMock(return_value=snapshot)
            state.interest_item_ids = lambda _: list(relations)
            state.rank_recommendations = rank_recommendations
            async with self.registry.serving(120):
                yield

        with patch.object(api, 'read_neighbors_async', AsyncMock(return_value=relations)), \
                patch.dict(os.environ, {'KAFKA_BOOTSTRAP_SERVERS': '', 'CONVERSION_DATABASE_DSN': ''}):
            async with serve(api.create_app(resources)) as port:
                async def verify(version):
                    status, result = await post(port, 'recommendations', {'source': 'loadtest'})
                    self.assertEqual(status, 200)
                    self.assertFalse(result['is_fallback'])
                    self.assertTrue(result['recommendations'])
                    self.assertEqual(result['rec_model_version'], version)

                await verify('rec-A')
                pinned = self.registry.pin()
                correct = self.components['feature_schema.json']
                # Have the pointer, manifest and schema agree with each other but not the runtime.
                old = self.version
                wrong = 'incompatible-definition'
                self.version = replace(old, feature_schema_version=wrong)
                self.components['feature_schema.json'] = encoded(dict(json.loads(correct), input_code_version=wrong))
                self.publish('rec-B', 'keep_rules')
                self.assertFalse(await self.registry.refresh())
                self.assertIs(self.registry.pin(), pinned)
                await verify('rec-A')
                self.version = old
                self.components['feature_schema.json'] = correct
                self.publish('rec-B', 'keep_rules')
                self.assertTrue(await self.registry.refresh())
                await verify('rec-B')
                print('T-CMP-03 recommendation: rec-A -> rejected -> rec-A HTTP 200 -> rec-B HTTP 200')


def prediction_request(inputs, run, number, version):
    event = f'compat:{number}'
    at = f'2019-11-03T00:00:0{number}.000Z'
    clock = f'2019-11-03T00:00:0{number}.125Z'
    produced = f'2026-12-15T00:00:0{number}.250Z'
    body = dict(schema_version=version, source='replay', replay_run_id=run,
                user_id='100', session_id='compat:1', raw_session_id='synthetic',
                event_id=event, input_event_id=event, sequence=number, event_type='cart',
                feature_revision=f'{run}:0:{number}', input_version='sequence-input-v1', inputs=inputs)
    # Independent wire examples: don't derive the old keys from the code under test.
    if version == '1':
        return dict(body, event_time_utc=at, replay_time_utc=clock, input_time_utc=at, produced_at_utc=produced)
    return dict(body, occurred_at=at, replay_clock_at=clock, input_occurred_at=at, produced_at=produced)


class ObservedClient(ConversionApiClient):
    def __init__(self, port):
        super().__init__(f'http://127.0.0.1:{port}', api.internal_token.decode(), 8)
        self.results = []

    def predict(self, value, request_id):
        result = super().predict(value, request_id)
        self.results.append((json.loads(value), result))
        return result


@unittest.skipUnless(os.getenv('COMPAT_TEST_LOCAL') and os.getenv('CONVERSION_TEST_DSN')
                     and os.getenv('COMPAT_TEST_KAFKA'), 'Requires disposable PostgreSQL and Kafka')
class ConversionCompatibility(ConversionS3Fixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        dsn = os.environ['CONVERSION_TEST_DSN']
        self.broker = os.environ['COMPAT_TEST_KAFKA']
        self.db = await self.enterAsyncContext(await psycopg.AsyncConnection.connect(dsn, autocommit=True))
        await self.db.execute(Path(__file__).with_name('sql').joinpath('conversion_predictions.sql').read_text())
        self.old = 'conversion-2026.12.02-1'
        self.new = 'conversion-2026.12.03-2'
        self.initial, _ = self.publish(self.old)
        env = self.s3_env(CONVERSION_DATABASE_DSN=dsn, KAFKA_BOOTSTRAP_SERVERS=self.broker,
                          CONVERSION_BUNDLE_REFRESH_SECONDS='120')
        self.enterContext(patch.dict(os.environ, env))
        self.app = api.create_app(empty_lifespan)
        self.port = await self.enterAsyncContext(serve(self.app))
        await self.app.state.conversion_pool.wait(timeout=8)
        self.run_id = uuid4().hex

    async def test_conversion_input_mismatch_keeps_previous_model(self):
        async def verify(number, pointer, probability):
            body = prediction_request(self.inputs, self.run_id, number, '2')
            status, result = await post(self.port, 'conversion-predictions', body)
            self.assertEqual(status, 200, result)
            self.assertEqual(result['status'], 'ok')
            self.assertEqual(result['conversion_model_version'], pointer['conversion_model_version'])
            self.assertEqual(result['model_bundle_sha256'], pointer['bundle_sha256'])
            self.assertAlmostEqual(result['purchase_probability'], probability)

        await verify(1, self.initial, 0.2)
        registry = self.app.state.conversion_models._bundles
        pinned = registry.pin()
        pointer, payload = self.publish(self.new, intercept_prob=0.25)
        wrong = 'sequence-input-incompatible'
        changed = encoded(dict(json.loads(payload), input_version=wrong))
        self.objects[pointer['bundle_key']] = changed
        pointer['bundle_sha256'] = sha256(changed).hexdigest()
        pointer['settings']['input_version'] = wrong
        self.objects[self.current_key] = encoded(pointer)
        self.assertFalse(await registry.refresh())
        self.assertIs(registry.pin(), pinned)
        # Use a new event. Replaying the first event would only verify the DB lookup.
        await verify(2, self.initial, 0.2)
        corrected, _ = self.publish(self.new, intercept_prob=0.25)
        self.assertTrue(await registry.refresh())
        await verify(3, corrected, 0.25)
        print('T-CMP-03 conversion:', self.old, 'retained HTTP 200, recovered', self.new)

    async def test_mixed_kafka_versions_and_retries(self):
        run = self.run_id
        original = [prediction_request(self.inputs, run, i, v) for i, v in enumerate('12121', 1)]
        retries = [original[0], prediction_request(self.inputs, run, 1, '2')]
        another = prediction_request(self.inputs, run + '-2', 1, '2')
        messages = [*original, *retries, another]
        results, feedback = await self.process(messages)
        # HTTP calls may finish out of partition order. Preserve counts including retries.
        self.assertCountEqual([encoded(body) for body, _ in results], [encoded(body) for body in messages])
        for _, result in results:
            self.assertEqual((result.outcome, result.http_status, result.conflict, result.invalid_input),
                             ('stored', 200, False, False), result)
        handled = Counter(body['schema_version'] for body, _ in results)
        self.assertEqual(handled, {'1': 4, '2': 4})
        rows = await (await self.db.execute("""
            SELECT replay_run_id, event_id, prediction_id, status, conversion_model_version,
                   published_at IS NOT NULL, occurred_at, input_occurred_at, replay_clock_at, produced_at
            FROM conversion.prediction WHERE source='replay' AND replay_run_id = ANY(%s)
        """, ([run, run + '-2'],))).fetchall()
        expected = {(m['replay_run_id'], m['event_id']): m for m in [*original, another]}
        self.assertCountEqual([(r, event) for r, event, *_ in rows], expected.keys())
        self.assertCountEqual(feedback, [tuple(row[:3]) for row in rows])
        by_format = Counter()
        for r, event, _, status, model, published, *times in rows:
            self.assertEqual((status, model, published), ('ok', self.old, True))
            message = expected[r, event]
            fields = ('occurred_at', 'input_occurred_at', 'replay_clock_at', 'produced_at')
            canonical = prediction_request(self.inputs, r, message['sequence'], '2')
            self.assertEqual([t.isoformat(timespec='milliseconds').replace('+00:00', 'Z') for t in times],
                             [canonical[key] for key in fields])
            if r == run:
                by_format[message['schema_version']] += 1
        self.assertEqual(by_format, {'1': 3, '2': 2})
        print('T-CMP-01 HTTP 200', dict(handled), 'unique in first run', dict(by_format),
              'retries 2, second run 1, rows', len(rows), 'feedback', len(feedback), 'missing 0, duplicates 0')

    async def test_concurrent_redelivery_publishes_once(self):
        # Delay the real Kafka send to overlap duplicate HTTP calls from the worker.
        publish = self.app.state.publish_feedback
        sends = []

        async def delayed(topic, key, message):
            sends.append(message['prediction_id'])
            await asyncio.sleep(0.25)
            await publish(topic, key, message)

        messages = [prediction_request(self.inputs, self.run_id, 1, v) for v in '12121212']
        with patch.object(self.app.state, 'publish_feedback', delayed):
            results, feedback = await self.process(messages)
        self.assertEqual(len(results), 8)
        for _, result in results:
            self.assertEqual((result.outcome, result.http_status, result.conflict, result.invalid_input),
                             ('stored', 200, False, False), result)
        rows = await (await self.db.execute("""
            SELECT replay_run_id, event_id, prediction_id FROM conversion.prediction
            WHERE replay_run_id = %s AND published_at IS NOT NULL
        """, (self.run_id,))).fetchall()
        print('Concurrent delivery: HTTP', len(results), 'rows', len(rows),
              'sends', len(sends), 'Kafka records', len(feedback))
        self.assertEqual(len(rows), 1)
        self.assertEqual(sends, [rows[0][2]])
        self.assertEqual(feedback, rows)

    def read_feedback(self, probe):
        # Disposable one-partition broker. Other tests have their own replay run IDs.
        part = TopicPartition('rec_feedback', 0)
        low, high = probe.get_watermark_offsets(part, timeout=5)
        part.offset = low
        probe.assign([part])
        records = []
        for _ in range(high - low):
            msg = probe.poll(5)
            self.assertIsNotNone(msg)
            self.assertIsNone(msg.error())
            body = json.loads(msg.value())
            if body['replay_run_id'] in (self.run_id, self.run_id + '-2'):
                self.assertEqual((body['schema_version'], body['status']), ('2', 'ok'))
                records.append((body['replay_run_id'], body['event_id'], body['prediction_id']))
        return records

    async def process(self, messages):
        args = parse_args(['--bootstrap-servers', self.broker, '--group-id', self.run_id,
                           '--topic', 'compat_' + self.run_id, '--concurrency', '8'])
        config = {'bootstrap.servers': self.broker}
        producer = Producer({**config, 'acks': 'all', 'message.timeout.ms': 12000})
        errors = []
        for body in messages:
            producer.produce(args.topic, encoded(body), key=body['user_id'], partition=0,
                             on_delivery=lambda error, msg: errors.append(error) if error else None)
        self.assertEqual(await asyncio.to_thread(producer.flush, 15), 0)
        self.assertEqual(errors, [])
        opts = {**config, 'group.id': args.group_id, 'enable.auto.commit': False,
                'enable.auto.offset.store': False, 'auto.offset.reset': 'error'}
        client = ObservedClient(self.port)
        worker = ConversionRequestWorker(Consumer(opts), producer, client, args,
                                         watermark_consumer=Consumer(opts))
        task = asyncio.create_task(asyncio.to_thread(worker.run))
        try:
            async with asyncio.timeout(40):
                while len(client.results) < len(messages):
                    if task.done():
                        await task
                        self.fail('Worker stopped before all responses arrived')
                    await asyncio.sleep(0.15)
        finally:
            worker.stop.set()
            await task
        # The worker drains pending HTTP calls and commits synchronously at shutdown.
        # A second consumer now observes the broker's final position, never startup state.
        probe = Consumer(opts)
        try:
            offsets = await asyncio.to_thread(probe.committed, [TopicPartition(args.topic, 0)], timeout=5)
            self.assertIsNone(offsets[0].error)
            self.assertEqual(offsets[0].offset, len(messages))
            return client.results, await asyncio.to_thread(self.read_feedback, probe)
        finally:
            await asyncio.to_thread(probe.close)
