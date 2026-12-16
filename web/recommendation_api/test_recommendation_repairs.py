"""Regression boundaries for serving version, card metadata and replay precision."""
import ast
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import lightgbm as lgb
import numpy as np

from ml.rec_model.price_policy import PRICE_POLICY
from reco.core import FEATURES
import online_session
from online_features import compute_feature_read_at
from online_ranking import prepare_ranking_assets, rank_recommendations
from ranking_input_version import runtime_input_code_version
from request_bundle import RequestBundles
from serving_tasks import FallbackRefresh, PersonalizationSkipped
import test_recommendation_input_parity as parity_fixtures
from test_recommendation_input_parity import CapturedPredictor, POLICY


class RecommendationDisplayTests(unittest.TestCase):
    def test_cards_use_the_catalog_values_used_for_scoring(self):
        _, _, rows, snapshot = parity_fixtures.RecommendationInputParityTests().fixture()
        snapshot['catalog'][3]['price'] = 0
        predictor = CapturedPredictor()
        bundle = parity_fixtures.fixture_bundle(predictor)
        result = rank_recommendations(bundle, snapshot, rows)
        self.assertEqual(len(result['items']), 10)
        item = next(row for row in result['items'] if row['item_id'] == '3')
        self.assertEqual((item['brand'], item['category'], item['price']), ('brand-3', 'category-0', None))
        self.assertTrue(any(row['price'] is not None for row in result['items']))
        self.assertTrue(all('brand' in row and 'category' in row and 'price' in row for row in result['items']))

    def test_personalized_shelf_keeps_interest_and_neighbors_below_popular_top_ten(self):
        _, _, _, snapshot = parity_fixtures.RecommendationInputParityTests().fixture()
        rows = {2: [(5, 0.8)], 3: [], 4: [(101, 0.9), (102, 0.7)]}
        snapshot['purchase_popularity'].update({101: 0, 102: 0})
        bundle = parity_fixtures.fixture_bundle(None, decision='keep_rules')
        before = rank_recommendations(bundle, snapshot, rows)
        self.assertNotIn('101', before['recommendations'])
        self.assertNotIn('102', before['recommendations'])
        snapshot['screen_related_only'] = True
        result = rank_recommendations(bundle, snapshot, rows)
        self.assertEqual(result['recommendations'], ['3', '2', '5', '101', '102'])
        self.assertEqual(result['recommendation_basis'], 'personalized')
        items = {item['item_id']: item for item in result['items']}
        for product in ('3', '2'):
            self.assertEqual(items[product]['personalization_sources'], ['session_interest'])
            self.assertEqual(items[product]['related_product_ids'], [])
        self.assertEqual(items['5']['related_product_ids'], ['2'])
        for product in ('101', '102'):
            self.assertEqual(items[product]['personalization_sources'], ['cf'])
            self.assertEqual(items[product]['related_product_ids'], ['4'])
        self.assertEqual([item['rank'] for item in result['items']], [1, 2, 3, 4, 5])
        self.assertEqual(result['candidate_count'], before['candidate_count'])
        self.assertEqual(result['ranking_mode'], before['ranking_mode'])
        snapshot['browser_purchases'] = [3, 101]
        self.assertEqual(rank_recommendations(bundle, snapshot, rows)['recommendations'], ['2', '5', '102'])
        rows[4] = []
        # A latest view without neighbors does not erase earlier personal evidence.
        self.assertEqual(rank_recommendations(bundle, snapshot, rows)['recommendations'], ['2', '5'])

    def test_related_shelf_does_not_use_zero_strength_relations(self):
        _, _, _, snapshot = parity_fixtures.RecommendationInputParityTests().fixture()
        snapshot['screen_related_only'] = True
        rows = {2: [], 3: [], 4: [(101, 0.0), (102, 0.7)]}
        result = rank_recommendations(parity_fixtures.fixture_bundle(None, decision='keep_rules'), snapshot, rows)
        self.assertEqual(result['recommendations'], ['3', '2', '102'])
        self.assertNotIn('101', result['recommendations'])
        positive = next(item for item in result['items'] if item['item_id'] == '102')
        self.assertEqual(positive['related_product_ids'], ['4'])
        self.assertEqual(positive['personalization_sources'], ['cf'])

    def test_personalized_shelf_uses_earlier_view_and_cart_when_latest_has_no_neighbors(self):
        _, _, _, snapshot = parity_fixtures.RecommendationInputParityTests().fixture()
        snapshot['screen_related_only'] = True
        rows = {2: [(101, 0.5)], 3: [(102, 0.6)], 4: []}
        result = rank_recommendations(parity_fixtures.fixture_bundle(None, decision='keep_rules'), snapshot, rows)
        self.assertEqual(result['recommendations'][:2], ['3', '2'])
        self.assertEqual(set(result['recommendations']), {'3', '2', '101', '102'})
        items = {item['item_id']: item for item in result['items']}
        self.assertEqual(items['101']['related_product_ids'], ['2'])
        self.assertEqual(items['102']['related_product_ids'], ['3'])
        self.assertNotIn('4', items)

    def test_personalized_shelf_keeps_prior_visit_interest_without_relations(self):
        _, _, _, snapshot = parity_fixtures.RecommendationInputParityTests().fixture(user='fixture-user', history=True)
        prior = snapshot['prior_interest'][1]
        prior.update(product_id=145, views=3, carted=True)
        snapshot['team_prior_interest'] = None
        snapshot['purchase_popularity'][145] = 0
        snapshot['screen_related_only'] = True
        rows = {2: [], 3: [], 4: [], 145: []}
        result = rank_recommendations(parity_fixtures.fixture_bundle(None, decision='keep_rules'), snapshot, rows)
        self.assertEqual(set(result['recommendations']), {'2', '3', '145'})
        prior_item = next(item for item in result['items'] if item['item_id'] == '145')
        self.assertEqual(prior_item['personalization_sources'], ['prior_visit_interest'])
        self.assertEqual(prior_item['related_product_ids'], [])


class FeatureReadPrecisionTests(unittest.TestCase):
    def test_precise_anchor_and_prior_interest_lift_the_read_clock(self):
        anchor = {'ts': 1572955200, 'event_time': '2019-11-05T12:00:00.386Z'}
        prior = [{'event_time_utc': '2019-11-05T12:00:00.750Z'}]
        self.assertEqual(compute_feature_read_at('2019-11-05T12:00:00.100Z', anchor, prior),
                         datetime(2019, 11, 5, 12, 0, 0, 750000, tzinfo=timezone.utc))

    def test_applied_subsecond_session_is_accepted_but_future_features_are_rejected(self):
        at = '2019-11-05T12:00:00.386Z'
        sid, run = 'web:precision', 'precision-run'
        position = {'run_id': run, 'partition': 0, 'offset': 2}
        event = {'event_id': sid, 'session_id': sid, 'session_start_event_id': sid,
                 'product_id': '1', 'event_type': 'view', 'user_id': None, 'occurred_at': at}
        result = {'session': {'feature_revision': run + ':0:2', 'as_of': at, 'available_at': at,
                  'features': {'session_start_event_id': sid, 'last_event_id': sid, 'event_count': 1},
                  'recent_viewed_products': ['1']}, 'current_events': [event], 'interest_products': [],
                  'browser_purchase_history': {'items': [], 'last_positions': {}}, 'purchase_history': None,
                  'user_batch': None, 'recent_interest': None, 'today_interest': None}
        payload = {'source': 'web', 'page': 'home', 'replay_status': 'replaying', 'last_action_position': position}
        current = {'session_id': sid, 'processed_position': position, 'last_accepted_at': at}
        read = datetime.fromisoformat(at)
        snapshot = online_session._build_snapshot(payload, current, result, None, None, run, read)
        self.assertEqual(snapshot['feature_read_at'], read)
        result['session']['available_at'] = '2019-11-05T12:00:00.387Z'
        with self.assertRaises(PersonalizationSkipped) as raised:
            online_session._build_snapshot(payload, current, result, None, None, run, read)
        self.assertEqual(raised.exception.reason, 'session_features_unavailable')


class SharedRefreshClockTests(unittest.TestCase):
    def test_late_request_cannot_rewind_shared_clock_even_after_retained_mode(self):
        refresh = FallbackRefresh(object(), lambda key: b'')
        newer = datetime(2019, 11, 6, 12, tzinfo=timezone.utc)
        refresh.observe('run', newer, 'replay')
        refresh.wake.clear()
        refresh.observe('run', '2019-11-05T12:00:00Z', 'replay')
        self.assertEqual(refresh.context, ('run', newer, False))
        self.assertFalse(refresh.wake.is_set())
        refresh.observe('run', None, 'retained')
        self.assertIsNone(refresh.context)
        refresh.observe('run', '2019-11-05T12:00:00Z', 'replay')
        self.assertEqual(refresh.context, ('run', newer, False))
        self.assertTrue(refresh.wake.is_set())

    def test_new_run_can_restart_earlier_and_day_changes_keep_the_periodic_refresh(self):
        refresh = FallbackRefresh(object(), lambda key: b'')
        refresh.observe('one', '2019-11-05T12:00:00Z', 'replay')
        refresh.wake.clear()
        refresh.observe('one', '2019-11-06T12:00:00Z', 'replay')
        self.assertFalse(refresh.wake.is_set())
        refresh.observe('two', '2019-11-01T12:00:00Z', 'replay')
        self.assertEqual(refresh.context, ('two', datetime(2019, 11, 1, 12, tzinfo=timezone.utc), False))
        self.assertTrue(refresh.wake.is_set())


class PackagedInputVersionTests(unittest.IsolatedAsyncioTestCase):
    def test_runtime_fingerprint_matches_the_packaged_training_function(self):
        import ml.rec_model.inference as inference
        root = Path(inference.__file__).resolve().parents[2]
        tree = ast.parse((root / 'ml/rec_model/lineage.py').read_text(encoding='utf-8-sig'))
        definitions = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                           and any(isinstance(target, ast.Name) and target.id == 'INPUT_MODULES' for target in node.targets))
        receipt = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'input_code_receipt')
        def source_module(name):
            base = root / 'data-pipeline' if name.startswith('reco.') else root
            return SimpleNamespace(__file__=str(base.joinpath(*name.split('.')).with_suffix('.py')))
        scheme = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == 'INPUT_VERSION_SCHEME' for target in node.targets))
        scope = {'ast': ast, 'sha256': sha256, 'json': json, 'Path': Path, 'sys': sys, 'INPUT_MODULES': definitions, 'INPUT_VERSION_SCHEME': scheme,
                 'importlib': SimpleNamespace(import_module=source_module)}
        # Execute the official fingerprint function, resolving source paths without
        # importing offline-only pyarrow or other training dependencies.
        exec(compile(ast.Module(body=[receipt], type_ignores=[]), '<packaged lineage>', 'exec'), scope)
        self.assertEqual(runtime_input_code_version(), scope['input_code_receipt']()['input_code_version'])

    async def test_self_consistent_foreign_input_version_keeps_loaded_bundle(self):
        supported = runtime_input_code_version()
        matrix = np.zeros((4, len(FEATURES)), dtype=np.float32)
        model = lgb.train({'objective': 'binary', 'verbosity': -1, 'num_threads': 1, 'min_data_in_leaf': 1},
                          lgb.Dataset(matrix, label=[0, 1, 0, 1], feature_name=FEATURES), num_boost_round=1)
        ranker, policy = model.model_to_string().encode(), json.dumps(POLICY).encode()
        selection = dict(parity_fixtures.fixture_bundle(None).assets.selection)
        selection.update(model_sha256=sha256(ranker).hexdigest(),
                         policy_sha256=sha256(policy).hexdigest(), retriever_version='ready')
        selection_bytes = json.dumps(selection, sort_keys=True).encode()
        selection_path = Path(self.enterContext(TemporaryDirectory())) / 'selection.json'
        selection_path.write_bytes(selection_bytes)
        self.enterContext(patch.dict(os.environ, {
            'REC_LEGACY_SELECTION_MODEL_VERSION': 'A',
            'REC_RANKING_SELECTION_FILE': str(selection_path),
            'REC_RANKING_SELECTION_SHA256': sha256(selection_bytes).hexdigest(),
        }))
        objects = {}
        def publish(version, input_version):
            schema = {'features': FEATURES, 'dtype': 'float32', 'price_policy': PRICE_POLICY, 'input_code_version': input_version}
            raw = json.dumps({'ranker.txt': ranker.decode(), 'policy.json': policy.decode(),
                              'feature_schema.json': json.dumps(schema)}).encode()
            objects['bundle-' + version] = raw
            objects['current'] = json.dumps({'mlflow_model': 'rec_recommendation', 'rec_model_version': version,
                'bundle_key': 'bundle-' + version, 'bundle_sha256': sha256(raw).hexdigest(),
                'settings': {'retriever_version': 'ready', 'ranker_version': sha256(ranker).hexdigest(),
                             'policy_version': sha256(policy).hexdigest(), 'feature_schema_version': input_version}}).encode()
        def load(version, raw):
            return prepare_ranking_assets({key: value.encode() for key, value in json.loads(raw).items()}, version=version)
        publish('A', supported)
        bundles = RequestBundles('current', objects.__getitem__, load)
        async with bundles.serving(60):
            self.assertEqual(bundles.pin().version.rec_model_version, 'A')
            publish('B', 'f' * 64 if supported != 'f' * 64 else 'e' * 64)
            with self.assertLogs('uvicorn.error', level='WARNING'):
                self.assertFalse(await bundles.refresh())
            self.assertEqual(bundles.pin().version.rec_model_version, 'A')
