"""Conversion bundle contract checks; fixtures contain synthetic coefficients."""
import asyncio
from hashlib import sha256
import io
import json
from math import log
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from botocore.exceptions import ClientError
from fastapi import FastAPI

from conversion_model import ConversionBundleVersion, ConversionModel, S3ModelLoader, conversion_resources
import conversion_predictions
from conversion_predictions import prediction
from ml.conversion_model.models.logistic.features import COLUMNS, NUMERIC


class ConversionBundleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.model_bytes = json.dumps({
            'version': 'sequence-logistic-v1', 'columns': list(COLUMNS),
            'scaled_columns': list(NUMERIC), 'mean': [0] * len(NUMERIC),
            'scale': [1] * len(NUMERIC), 'coefficients': [0] * len(COLUMNS), 'intercept': 0,
        }).encode()
        self.inputs = {
            'sequence_actions': 2, 'same_product_view_run': 0, 'product_switch_rate': 1.0,
            'returned_to_product': 0, 'last_pair': 'view_cart_other', 'product_pattern': 'AB',
        }

    def stage(self, *, calibration=None, input_version='sequence-input-v1'):
        payload = json.dumps({
            'model_json': self.model_bytes.decode(), 'input_version': input_version,
            'coupon': [0.1, 0.3], 'calibration': calibration,
        }, indent=2).encode() + b'\n'
        pointer = {
            'conversion_model_version': 'conversion-2026.12.02-1',
            'bundle_key': 'conversion_model/bundles/conversion-2026.12.02-1/purchase.json',
            'bundle_sha256': sha256(payload).hexdigest(),
            'settings': {'input_version': 'sequence-input-v1', 'coupon': [0.1, 0.3]},
        }
        (self.directory / 'purchase.json').write_bytes(payload)
        self.write_pointer(pointer)
        return pointer

    def write_pointer(self, pointer):
        (self.directory / 'current.json').write_text(json.dumps(pointer), encoding='utf-8')

    def test_bundle_preserves_raw_hash_version_and_prediction_metadata(self):
        pointer = self.stage()
        model = ConversionModel.load(self.directory)
        self.assertEqual(model.version, pointer['conversion_model_version'])
        self.assertEqual(model.bundle_sha256, pointer['bundle_sha256'])
        self.assertEqual(model.scorer.artifact_sha256, sha256(self.model_bytes).hexdigest())
        self.assertNotEqual(model.bundle_sha256, model.scorer.artifact_sha256)
        fields = {
            'event_id': 'event-1', 'input_event_id': 'event-1',
            'occurred_at': '2019-11-01T00:00:00.000Z',
            'input_occurred_at': '2019-11-01T00:00:00.000Z',
            'input_version': model.input_version, 'feature_revision': 'run:0:1',
            'inputs': self.inputs,
        }
        for version, expected_status in ((model.input_version, 'ok'), ('wrong-input', 'invalid_input')):
            with self.subTest(input_version=version):
                row = prediction(model, {**fields, 'input_version': version}, self.inputs)
                self.assertEqual(row['status'], expected_status)
                self.assertEqual(row['model_bundle_sha256'], pointer['bundle_sha256'])
                self.assertEqual(row['conversion_model_version'], pointer['conversion_model_version'])

    def test_uses_official_calibration_before_coupon_decision(self):
        self.stage(calibration={
            'format': 'logit-sigmoid-v1', 'model_sha256': sha256(self.model_bytes).hexdigest(),
            'slope': 1.0, 'intercept': log(0.2 / 0.8),
        })
        model = ConversionModel.load(self.directory)
        result = model.scorer.predict(self.inputs)
        self.assertAlmostEqual(result['purchase_probability'], 0.2)
        self.assertTrue(result['coupon_eligible'])
        self.assertEqual(result['model_bundle_sha256'], model.bundle_sha256)

    def test_tampered_bundle_is_rejected_even_when_legacy_files_are_valid(self):
        self.stage_legacy()
        self.stage()
        path = self.directory / 'purchase.json'
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'bundle checksum'):
            ConversionModel.load(self.directory)

    def test_rejects_invalid_version_and_pointer_settings(self):
        original = self.stage()
        variants = [
            {**original, 'conversion_model_version': 'unverified'},
            {**original, 'conversion_model_version': None},
            {**original, 'settings': {'input_version': 'other', 'coupon': [0.1, 0.3]}},
            {**original, 'settings': {'input_version': 'sequence-input-v1', 'coupon': [0.1, 0.4]}},
            {**original, 'bundle_key': 'different.json'},
        ]
        for pointer in variants:
            with self.subTest(pointer=pointer):
                self.write_pointer(pointer)
                with self.assertRaises(ValueError):
                    ConversionModel.load(self.directory)

    def test_rejects_bundle_input_version_even_with_matching_hash(self):
        self.stage(input_version='unsupported-sequence-input')
        with self.assertRaisesRegex(ValueError, 'input or coupon settings'):
            ConversionModel.load(self.directory)

    def test_rejects_calibration_for_another_model(self):
        self.stage(calibration={
            'format': 'logit-sigmoid-v1', 'model_sha256': '0' * 64,
            'slope': 1.0, 'intercept': 0.0,
        })
        with self.assertRaisesRegex(ValueError, 'calibration file'):
            ConversionModel.load(self.directory)

    def stage_legacy(self):
        (self.directory / 'logistic.json').write_bytes(self.model_bytes)
        (self.directory / 'receipt.json').write_text(json.dumps({
            'deploy_version': 'conversion-2026.11.29-1',
            'feature_version': 'sequence-input-v1', 'model_sha256': sha256(self.model_bytes).hexdigest(),
        }), encoding='utf-8')

    def test_legacy_handoff_keeps_bundle_hash_unknown(self):
        self.stage_legacy()
        model = ConversionModel.load(self.directory)
        self.assertEqual(model.version, 'conversion-2026.11.29-1')
        self.assertIsNone(model.bundle_sha256)
        self.assertAlmostEqual(model.scorer.predict(self.inputs)['purchase_probability'], 0.5)


class ConversionS3Fixture:
    def setUp(self):
        self.model_bytes = json.dumps({
            'version': 'sequence-logistic-v1', 'columns': list(COLUMNS),
            'scaled_columns': list(NUMERIC), 'mean': [0] * len(NUMERIC),
            'scale': [1] * len(NUMERIC), 'coefficients': [0] * len(COLUMNS), 'intercept': 0,
        }).encode()
        self.inputs = {
            'sequence_actions': 2, 'same_product_view_run': 0, 'product_switch_rate': 1.0,
            'returned_to_product': 0, 'last_pair': 'view_cart_other', 'product_pattern': 'AB',
        }
        self.objects = {}
        self.bucket = 'conversion-test-bucket'
        self.current_key = 'models/conversion_model/current.json'
        self.s3_reads = []
        self.s3_client = self.enterContext(patch('conversion_model.boto3.client')).return_value
        self.s3_client.get_object.side_effect = self._get_object

    def _get_object(self, *, Bucket, Key):
        self.assertEqual(Bucket, self.bucket)
        self.s3_reads.append(Key)
        value = self.objects.get(Key)
        if value is None:
            raise ClientError({'Error': {'Code': 'NoSuchKey', 'Message': 'Not found'}}, 'GetObject')
        if isinstance(value, Exception):
            raise value
        return {'Body': io.BytesIO(value)}

    def publish(self, version, *, intercept_prob=0.2, extra_pointer=None):
        calibration = {
            'format': 'logit-sigmoid-v1',
            'model_sha256': sha256(self.model_bytes).hexdigest(),
            'slope': 1.0,
            'intercept': log(intercept_prob / (1.0 - intercept_prob)),
        }
        payload = json.dumps({
            'model_json': self.model_bytes.decode(),
            'input_version': 'sequence-input-v1',
            'coupon': [0.1, 0.3],
            'calibration': calibration,
        }, indent=2).encode() + b'\n'
        bundle_key = f'models/conversion_model/bundles/{version}/purchase.json'
        self.objects[bundle_key] = payload
        pointer = {
            'mlflow_model': 'rec_conversion',
            'conversion_model_version': version,
            'bundle_key': bundle_key,
            'bundle_sha256': sha256(payload).hexdigest(),
            'settings': {'input_version': 'sequence-input-v1', 'coupon': [0.1, 0.3]},
            'mlflow_version': '3',
            'transition_id': 'a' * 64,
            'publication': {'intent': {'action': 'promote', 'target_version': version}},
        }
        if extra_pointer:
            pointer.update(extra_pointer)
        self.objects[self.current_key] = json.dumps(pointer).encode()
        return pointer, payload

    def s3_env(self, **overrides):
        env = {
            'CONVERSION_BUNDLE_BUCKET': self.bucket,
            'CONVERSION_CURRENT_KEY': self.current_key,
            'CONVERSION_S3_ENDPOINT_URL': 'http://rustfs.local:9000',
            'CONVERSION_BUNDLE_REFRESH_SECONDS': '0.02',
            'CONVERSION_MODEL_DIR': '/nonexistent/conversion/dir',
            'KAFKA_BOOTSTRAP_SERVERS': '',
            'CONVERSION_DATABASE_DSN': '',
        }
        env.update(overrides)
        return env

    async def _wait_for_version(self, loader, expected_version):
        deadline = asyncio.get_running_loop().time() + 3.0
        while asyncio.get_running_loop().time() < deadline:
            model = await loader.get()
            if model is not None and model.version == expected_version:
                return model
            await asyncio.sleep(0.01)
        self.fail(f'Timed out waiting for conversion model version {expected_version}')


class ConversionS3BundleTests(ConversionS3Fixture, unittest.IsolatedAsyncioTestCase):
    async def test_hot_reloads_when_s3_current_version_changes_without_local_dir(self):
        v1 = self.publish('conversion-2026.12.02-1', intercept_prob=0.2)[0]
        app = FastAPI()
        with patch.dict(os.environ, self.s3_env(), clear=True):
            async with conversion_resources(app):
                self.assertIsInstance(app.state.conversion_models, S3ModelLoader)
                first = await app.state.conversion_models.get()
                self.assertIsNotNone(first)
                self.assertEqual(first.version, 'conversion-2026.12.02-1')
                self.assertEqual(first.bundle_sha256, v1['bundle_sha256'])
                self.assertAlmostEqual(first.scorer.predict(self.inputs)['purchase_probability'], 0.2)

                # Unchanged pointer must not re-download purchase.json.
                reads_before = len(self.s3_reads)
                self.assertTrue(await app.state.conversion_models._bundles.refresh())
                self.assertEqual(self.s3_reads[reads_before:], [self.current_key])

                v2 = self.publish('conversion-2026.12.03-2', intercept_prob=0.25)[0]
                second = await self._wait_for_version(app.state.conversion_models, 'conversion-2026.12.03-2')
                self.assertEqual(second.bundle_sha256, v2['bundle_sha256'])
                self.assertAlmostEqual(second.scorer.predict(self.inputs)['purchase_probability'], 0.25)
                # Earlier pinned reference remains valid and unchanged.
                self.assertEqual(first.version, 'conversion-2026.12.02-1')
                self.assertAlmostEqual(first.scorer.predict(self.inputs)['purchase_probability'], 0.2)
        self.s3_client.close.assert_called_once()

    async def test_keeps_previous_model_on_fetch_failure_hash_mismatch_or_bad_pointer(self):
        v1, _ = self.publish('conversion-2026.12.02-1', intercept_prob=0.2)
        app = FastAPI()
        with patch.dict(os.environ, self.s3_env(CONVERSION_BUNDLE_REFRESH_SECONDS='3600'), clear=True):
            async with conversion_resources(app):
                bundles = app.state.conversion_models._bundles
                original = await app.state.conversion_models.get()
                self.assertEqual(original.version, 'conversion-2026.12.02-1')

                # 1. Missing purchase.json / S3 error
                v2, _ = self.publish('conversion-2026.12.03-2', intercept_prob=0.25)
                del self.objects[v2['bundle_key']]
                with self.assertLogs('uvicorn.error', level='WARNING') as logs:
                    self.assertFalse(await bundles.refresh())
                self.assertIn('retained_version=conversion-2026.12.02-1', '\n'.join(logs.output))
                self.assertIs(app.state.conversion_models.current, original)

                # 2. Tampered purchase.json bytes (SHA-256 mismatch)
                self.publish('conversion-2026.12.03-2', intercept_prob=0.25)
                self.objects[v2['bundle_key']] += b' '
                with self.assertLogs('uvicorn.error', level='WARNING'):
                    self.assertFalse(await bundles.refresh())
                self.assertIs(app.state.conversion_models.current, original)

                # 3. Wrong mlflow_model or wrong settings
                for bad_extra in (
                    {'mlflow_model': 'rec_recommendation'},
                    {'settings': {'input_version': 'sequence-input-v1', 'coupon': [0.1, 0.4]}},
                    {'bundle_key': 'models/conversion_model/bundles/other.json'},
                ):
                    self.publish('conversion-2026.12.03-2', intercept_prob=0.25, extra_pointer=bad_extra)
                    with self.assertLogs('uvicorn.error', level='WARNING'):
                        self.assertFalse(await bundles.refresh())
                    self.assertIs(app.state.conversion_models.current, original)

                # 4. Recovery once valid v2 is published
                self.publish('conversion-2026.12.03-2', intercept_prob=0.25)
                self.assertTrue(await bundles.refresh())
                self.assertEqual(app.state.conversion_models.current.version, 'conversion-2026.12.03-2')

    async def test_cold_startup_failure_stays_alive_and_recovers_on_refresh(self):
        app = FastAPI()
        with patch.dict(os.environ, self.s3_env(CONVERSION_BUNDLE_REFRESH_SECONDS='3600'), clear=True), \
                self.assertLogs('uvicorn.error', level='WARNING'):
            async with conversion_resources(app):
                self.assertIsNone(app.state.conversion_models.current)
                self.assertIsNone(await app.state.conversion_models.get())
                self.publish('conversion-2026.12.02-1', intercept_prob=0.2)
                self.assertTrue(await app.state.conversion_models._bundles.refresh())
                self.assertEqual((await app.state.conversion_models.get()).version, 'conversion-2026.12.02-1')

    async def test_s3_config_validation_and_rec_fallback(self):
        # Partial config: bucket or endpoint without CONVERSION_CURRENT_KEY must fail fast.
        for bad_env in (
            {'CONVERSION_BUNDLE_BUCKET': self.bucket},
            {'CONVERSION_S3_ENDPOINT_URL': 'http://rustfs.local:9000'},
            {'CONVERSION_CURRENT_KEY': self.current_key},
        ):
            app = FastAPI()
            with self.subTest(bad_env=bad_env), patch.dict(os.environ, bad_env, clear=True):
                with self.assertRaises(RuntimeError):
                    async with conversion_resources(app):
                        pass

        # Fallback to REC_BUNDLE_BUCKET and REC_S3_ENDPOINT_URL when CONVERSION_* counterparts are unset.
        self.publish('conversion-2026.12.02-1', intercept_prob=0.2)
        app = FastAPI()
        env = {
            'REC_BUNDLE_BUCKET': self.bucket,
            'REC_S3_ENDPOINT_URL': 'http://rec-rustfs.local:9000',
            'CONVERSION_CURRENT_KEY': self.current_key,
            'CONVERSION_BUNDLE_REFRESH_SECONDS': '60',
        }
        with patch.dict(os.environ, env, clear=True):
            async with conversion_resources(app):
                self.assertEqual((await app.state.conversion_models.get()).version, 'conversion-2026.12.02-1')
        self.assertEqual(
            self.s3_client.call_args if hasattr(self.s3_client, 'call_args') else None,
            None,
        )

    def test_conversion_bundle_version_normalizes_digest_and_validates_fields(self):
        v1 = self.publish('conversion-2026.12.02-1')[0]
        v1_upper = {**v1, 'bundle_sha256': v1['bundle_sha256'].upper()}
        parsed = ConversionBundleVersion.from_current(json.dumps(v1_upper).encode())
        self.assertEqual(parsed.bundle_sha256, v1['bundle_sha256'].lower())
        self.assertEqual(parsed.coupon, (0.1, 0.3))

    @unittest.skipUnless(os.getenv('CONVERSION_TEST_DSN'), 'CONVERSION_TEST_DSN is not set')
    async def test_postgres_prediction_rows_record_model_version_across_hot_reload(self):
        import psycopg

        dsn = os.environ['CONVERSION_TEST_DSN']
        ddl = (Path(__file__).resolve().parent / 'sql' / 'conversion_predictions.sql').read_text(encoding='utf-8')
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            await conn.execute(ddl)

        v1 = self.publish('conversion-2026.12.02-1', intercept_prob=0.2)[0]
        app = FastAPI()
        env = self.s3_env(CONVERSION_DATABASE_DSN=dsn, CONVERSION_BUNDLE_REFRESH_SECONDS='0.02')
        with patch.dict(os.environ, env, clear=True):
            async with conversion_resources(app):
                await app.state.conversion_pool.wait(timeout=4)

                async def record_event(event_id, session_id, seq):
                    at = f'2019-11-04T16:01:2{seq}.000Z'
                    body = {
                        'schema_version': '2', 'source': 'test', 'replay_run_id': None,
                        'user_id': 'test-user-1', 'raw_session_id': f'test-raw-{session_id}',
                        'session_id': session_id, 'event_id': event_id, 'sequence': seq,
                        'event_type': 'view', 'occurred_at': at, 'replay_clock_at': at,
                        'produced_at': at, 'input_event_id': event_id, 'input_occurred_at': at,
                        'input_version': 'sequence-input-v1', 'feature_revision': f'run232:0:{seq}',
                        'inputs': dict(self.inputs),
                    }
                    event = conversion_predictions.Event.model_validate(body)
                    fields = conversion_predictions.request_fields(body, event)
                    request = SimpleNamespace(app=app, state=SimpleNamespace(request_id=str(uuid4())))
                    return await conversion_predictions.save(request, fields, body['inputs'])

                s1 = f'test-s1-{uuid4()}'
                s2 = f'test-s2-{uuid4()}'
                e1 = f'test-e1-{uuid4()}'
                e2 = f'test-e2-{uuid4()}'
                res1 = await record_event(e1, s1, 1)
                self.assertEqual(res1['conversion_model_version'], 'conversion-2026.12.02-1')
                self.assertEqual(res1['model_bundle_sha256'], v1['bundle_sha256'])

                v2 = self.publish('conversion-2026.12.03-2', intercept_prob=0.25)[0]
                await self._wait_for_version(app.state.conversion_models, 'conversion-2026.12.03-2')

                res2 = await record_event(e2, s2, 2)
                self.assertEqual(res2['conversion_model_version'], 'conversion-2026.12.03-2')
                self.assertEqual(res2['model_bundle_sha256'], v2['bundle_sha256'])

                async with app.state.conversion_pool.connection() as conn:
                    rows = await (await conn.execute(
                        """SELECT event_id, conversion_model_version, model_bundle_sha256
                           FROM conversion.prediction
                           WHERE event_id = ANY(%s)
                           ORDER BY sequence""",
                        ([e1, e2],),
                    )).fetchall()
                self.assertEqual(rows, [
                    (e1, 'conversion-2026.12.02-1', v1['bundle_sha256']),
                    (e2, 'conversion-2026.12.03-2', v2['bundle_sha256']),
                ])
