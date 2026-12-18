"""The model HTTP checks must fail on a plausible but incorrect 200 response."""
import importlib.util
from hashlib import sha256
import json
import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

HERE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('probe', HERE.parent / 'backend/check-model-http.py')
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


class ModelHttpTests(TestCase):
    def setUp(self):
        self.ids = ['2', '3', '4']
        self.ref = {'rec_model_version': 'rec-v1',
                    'settings': {'ranker_version': 'ranker', 'retriever_version': 'relation'}}
        self.case = {'recommendation': {'objects': {'rec/current.json': json.dumps(self.ref)}}}
        self.good = {'status': 'ok', 'is_fallback': False, 'rec_model_version': 'rec-v1',
                     'ranking_mode': 'protected_interest_then_lightgbm', 'feature_revision': probe.POSITION,
                     **self.ref['settings'], 'recommendations': self.ids,
                     'items': [{'item_id': pid, 'rank': rank} for rank, pid in enumerate(self.ids, 1)]}

    def test_200_requires_the_pinned_model_and_feature_revision(self):
        with patch.object(probe, 'request', return_value=(200, self.good)):
            probe.check_recommendations(self.case, self.ids)
        for field, value in [('is_fallback', True), ('status', 'fallback'), ('rec_model_version', 'old'),
                             ('ranker_version', 'other'), ('retriever_version', 'other'),
                             ('ranking_mode', 'rules'), ('feature_revision', 'stale'), ('items', [])]:
            with self.subTest(field=field), patch.object(probe, 'request', return_value=(200, {**self.good, field: value})):
                with self.assertRaises(AssertionError):
                    probe.check_recommendations(self.case, self.ids)

    def test_successful_refresh_cannot_return_the_previous_ranking(self):
        with patch.object(probe, 'request', return_value=(200, self.good)):
            with self.assertRaisesRegex(AssertionError, 'Unexpected product order'):
                probe.check_recommendations(self.case, ['3', '4', '5'])

    def test_corrupt_selection_still_has_valid_outer_checksums(self):
        key = 'rec/serving-selection.json'
        original = {key: json.dumps({'model_sha256': 'b' * 64}), 'rec/current.json': '{}',
                    'rec/manifest.json': '{"checksums": {}}'}
        bad = probe.mismatched_selection(original)
        current = json.loads(bad['rec/current.json'])
        checksums = json.loads(bad['rec/manifest.json'])['checksums']
        self.assertEqual(current['bundle_sha256'], sha256(bad['rec/manifest.json'].encode()).hexdigest())
        self.assertEqual(checksums['serving-selection.json'], sha256(bad[key].encode()).hexdigest())
        self.assertEqual(json.loads(original[key])['model_sha256'], 'b' * 64)
        self.assertEqual(json.loads(bad[key])['model_sha256'], '0' * 64)

    def test_conversion_rejects_wrong_probability_or_model_before_accepting_the_db_row(self):
        ref = {'conversion_model_version': 'conversion-v2', 'settings': {'input_version': 'v1'},
               'bundle_sha256': 'a' * 64}
        outcome = {'coupon_eligible': False, 'purchase_probability': 0.01}
        case = {'conversion': {'objects': {'conversion/current.json': json.dumps(ref)},
                               'rows': [{}] * 4, 'expected': [outcome] * 4}}
        valid = {**outcome, 'status': 'ok', 'reason': None, 'conversion_model_version': 'conversion-v2',
                 'model_bundle_sha256': ref['bundle_sha256']}
        for field, value in [('model_bundle_sha256', 'b' * 64), ('purchase_probability', 0.85),
                             ('conversion_model_version', 'conversion-v1'), ('coupon_eligible', True)]:
            with self.subTest(field=field), patch.dict(sys.modules, {'psycopg': MagicMock()}):
                with patch.object(probe, 'request', return_value=(200, {**valid, field: value})):
                    with self.assertRaises(AssertionError):
                        probe.check_predictions(case)

    def test_dispatcher_requires_http_before_push(self):
        job = (HERE / 'Jenkinsfile').read_text(encoding='utf8')
        gate = 'check-model-compatibility.sh "$API_IMAGE" "$ML_IMAGE" --http'
        self.assertLess(job.index(gate), job.index('dockerhub-push'))
        checker = (HERE.parent / 'backend/check-model-compatibility.sh').read_text(encoding='utf8')
        self.assertIn('sh "$here/check-model-http.sh" "$api" "$case_file"', checker)
