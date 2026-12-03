"""Conversion bundle contract checks; fixtures contain synthetic coefficients."""
from hashlib import sha256
import json
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from conversion_model import ConversionModel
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
