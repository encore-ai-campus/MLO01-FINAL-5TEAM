"""Verify selected rankings, checked deployment files, and the API fallback boundary."""

from contextlib import asynccontextmanager
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from ml.rec_model import inference
from ml.rec_model.price_policy import PRICE_POLICY
from reco.core import FEATURES

import online_ranking
from ranking_input_version import runtime_input_code_version
from request_bundle import BundleVersion, RequestBundles
import test_recommendation_input_parity as parity
import test_redis_failover as route_fixture


class SelectionFixture:
    def prepare_fixture(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / 'serving-selection.json'
        self.components = {
            'ranker.txt': b'synthetic model; native feature-name check is a test double',
            'policy.json': json.dumps(parity.POLICY, sort_keys=True).encode(),
            'feature_schema.json': json.dumps({
                'features': FEATURES, 'dtype': 'float32', 'price_policy': PRICE_POLICY,
                'input_code_version': runtime_input_code_version(),
            }).encode(),
        }
        self.version = BundleVersion(
            rec_model_version='fixture-rec', retriever_version='fixture-cf',
            ranker_version=sha256(self.components['ranker.txt']).hexdigest(),
            feature_schema_version=runtime_input_code_version(),
            policy_version=sha256(self.components['policy.json']).hexdigest(),
            bundle_key='fixture/manifest.json', bundle_sha256=sha256(b'fixture manifest').hexdigest(),
        )
        self.selection = dict(parity.fixture_bundle(None, decision='keep_rules').assets.selection)
        self.selection.update(model_sha256=self.version.ranker_version,
                              policy_sha256=self.version.policy_version)
        self.valid_bytes = json.dumps(self.selection, sort_keys=True).encode()
        self.path.write_bytes(self.valid_bytes)
        self.enterContext(patch.dict(os.environ, {
            'REC_LEGACY_SELECTION_MODEL_VERSION': self.version.rec_model_version,
            'REC_RANKING_SELECTION_FILE': str(self.path),
            'REC_RANKING_SELECTION_SHA256': sha256(self.valid_bytes).hexdigest(),
        }))
        self.predictor = Mock()
        self.predictor.feature_name.return_value = FEATURES
        self.predictor_factory = self.enterContext(
            patch.object(online_ranking.RankingAssets, 'predictor', return_value=self.predictor))

    def prepare(self):
        return online_ranking.prepare_ranking_assets(self.components, version=self.version)


class RankingSelectionFileTests(SelectionFixture, unittest.TestCase):
    def setUp(self):
        self.prepare_fixture()

    def test_reviewed_rules_file_preserves_model_policy_and_feature_contract(self):
        before = dict(self.components)
        assets = self.prepare()
        self.assertEqual(assets.selection['decision'], 'keep_rules')
        self.assertEqual(assets.policy['demo_ranking_mode'], 'protected_interest_then_lightgbm')
        self.assertEqual(assets.model_sha256, self.version.ranker_version)
        self.assertEqual(assets.policy_sha256, self.version.policy_version)
        self.assertEqual(self.components, before)
        self.predictor.predict.assert_not_called()
        with self.assertRaises(TypeError):
            assets.selection['mode'] = 'hybrid'

    def test_missing_unreadable_or_unverified_selection_is_rejected(self):
        valid_hash = sha256(self.valid_bytes).hexdigest()
        cases = [('', valid_hash), (str(self.path), ''),
                 (str(self.root / 'missing.json'), valid_hash),
                 (str(self.path), '0' * 64), (str(self.path), 'not-a-checksum')]
        for path, expected in cases:
            with self.subTest(path=path, expected=expected), patch.dict(os.environ, {
                'REC_RANKING_SELECTION_FILE': path, 'REC_RANKING_SELECTION_SHA256': expected,
            }):
                with self.assertRaises((OSError, ValueError)):
                    self.prepare()
        self.predictor_factory.assert_not_called()

    def test_corrupt_json_with_matching_file_checksum_is_rejected(self):
        self.path.write_bytes(b'{invalid json')
        os.environ['REC_RANKING_SELECTION_SHA256'] = sha256(self.path.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            self.prepare()
        self.predictor_factory.assert_not_called()

    def test_selection_for_another_model_policy_or_relation_is_rejected(self):
        for field, wrong in [('model_sha256', 'b' * 64), ('policy_sha256', 'b' * 64),
                             ('retriever_version', 'other-relation'), ('scope', 'unreviewed'),
                             ('mode', 'hybrid'), ('comparison_sha256', 'not-a-checksum')]:
            with self.subTest(field=field):
                self.path.write_text(json.dumps({**self.selection, field: wrong}))
                os.environ['REC_RANKING_SELECTION_SHA256'] = sha256(self.path.read_bytes()).hexdigest()
                with self.assertRaises(ValueError):
                    self.prepare()
        self.predictor_factory.assert_not_called()

    def test_rejected_selection_logs_specific_reason_warning(self):
        valid_hash = sha256(self.valid_bytes).hexdigest()
        cases = [
            ('', '', 'missing_selection_config'),
            ('', valid_hash, 'missing_selection_file_config'),
            (str(self.path), '', 'missing_selection_sha256_config'),
            (str(self.path), '0' * 64, 'selection_checksum_mismatch'),
        ]
        for path, expected, reason in cases:
            with self.subTest(reason=reason), patch.dict(os.environ, {
                'REC_RANKING_SELECTION_FILE': path, 'REC_RANKING_SELECTION_SHA256': expected,
            }):
                with self.assertLogs(online_ranking.logger, level='WARNING') as captured:
                    with self.assertRaises(ValueError):
                        self.prepare()
                self.assertTrue(any(f'ranking_selection_rejected reason={reason}' in line for line in captured.output))

        for field, wrong, reason in [
            ('model_sha256', 'b' * 64, 'selection_model_mismatch'),
            ('policy_sha256', 'b' * 64, 'selection_policy_mismatch'),
            ('retriever_version', 'other-relation', 'selection_relation_mismatch'),
        ]:
            with self.subTest(reason=reason):
                self.path.write_text(json.dumps({**self.selection, field: wrong}))
                os.environ['REC_RANKING_SELECTION_SHA256'] = sha256(self.path.read_bytes()).hexdigest()
                with self.assertLogs(online_ranking.logger, level='WARNING') as captured:
                    with self.assertRaises(ValueError):
                        self.prepare()
                self.assertTrue(any(f'ranking_selection_rejected reason={reason}' in line for line in captured.output))

        self.path.write_bytes(self.valid_bytes)
        os.environ['REC_RANKING_SELECTION_SHA256'] = valid_hash
        bad_components = {**self.components, 'feature_schema.json': json.dumps({'features': [], 'dtype': 'float32'}).encode()}
        with self.assertLogs(online_ranking.logger, level='WARNING') as captured:
            with self.assertRaises(ValueError):
                online_ranking.prepare_ranking_assets(bad_components, version=self.version)
        self.assertTrue(any('ranking_bundle_rejected' in line for line in captured.output))


class SelectedRankingTests(unittest.TestCase):
    def test_rules_preserve_actual_candidates_order_reasons_and_versions_without_scoring(self):
        offline, event, relations, snapshot = parity.RecommendationInputParityTests().fixture()
        bundle = parity.fixture_bundle(None, decision='keep_rules')
        bundle.assets.predictor = Mock(side_effect=AssertionError('Rules must not request model scoring'))
        output = online_ranking.rank_recommendations(bundle, snapshot, relations)
        expected = inference.rank_team_request(
            offline, event, online_ranking._RelationRows(bundle.version.retriever_version, relations),
            mode='rules', rec_model_version=bundle.version.rec_model_version,
            current_events=online_ranking._events(snapshot, offline, int(snapshot['feature_read_at'].timestamp())),
            prior_interest=snapshot['team_prior_interest'],
            feature_read_at=int(snapshot['feature_read_at'].timestamp()),
            user_purchases=snapshot['user_purchases'], browser_purchases=snapshot['browser_purchases'],
        )
        self.assertEqual(output['ranking_mode'], 'cart_recent_purchase_popularity')
        self.assertIsNone(output['ranker_version'])
        self.assertEqual((output['candidate_count'], output['feature_count']), (100, 18))
        selected_items = [{**item, 'item_id': str(item['item_id']),
                           'related_product_ids': [str(pid) for pid in item['related_product_ids']]}
                          for item in expected['items']]
        self.assertEqual([{name: item[name] for name in selected}
                          for item, selected in zip(output['items'], selected_items)], selected_items)
        for item in output['items']:
            metadata = offline.metadata[int(item['item_id'])]
            self.assertEqual({name: item[name] for name in ('brand', 'category', 'price')},
                             {name: metadata[name] for name in ('brand', 'category', 'price')})
        self.assertEqual(output['rec_model_version'], expected['rec_model_version'])
        self.assertEqual(output['retriever_version'], expected['retriever_version'])
        bundle.assets.predictor.assert_not_called()

    def test_hybrid_uses_selected_model_and_reports_actual_counts(self):
        _, _, relations, snapshot = parity.RecommendationInputParityTests().fixture()
        predictor = parity.CapturedPredictor()
        bundle = parity.fixture_bundle(predictor)
        output = online_ranking.rank_recommendations(bundle, snapshot, relations)
        self.assertEqual(output['ranking_mode'], 'protected_interest_then_lightgbm')
        self.assertEqual(output['ranker_version'], bundle.version.ranker_version)
        self.assertEqual(predictor.matrix.shape, (100, 18))
        self.assertEqual((output['candidate_count'], output['feature_count']), (100, 18))


class RankingSelectionRouteTests(SelectionFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.prepare_fixture()
        _, _, self.relations, self.snapshot = parity.RecommendationInputParityTests().fixture()
        self.registry = RequestBundles(
            'fixture/current.json', lambda _: b'fixture manifest',
            lambda version, _: online_ranking.prepare_ranking_assets(self.components, version=version),
            parse_version=lambda _: self.version,
        )

        @asynccontextmanager
        async def offline(app):
            app.state.request_bundles = self.registry
            app.state.relation_pool = object()
            app.state.read_session_inputs = AsyncMock(return_value=self.snapshot)
            app.state.interest_item_ids = lambda _: list(self.relations)
            app.state.rank_recommendations = online_ranking.rank_recommendations
            yield

        self.enterContext(patch.object(route_fixture.api, 'read_neighbors_async',
                                      AsyncMock(return_value=self.relations)))
        self.app = route_fixture.api.create_app(offline)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))

    async def test_corrupt_selection_returns_nonempty_fallback_then_recovers(self):
        self.path.write_bytes(b'corrupt selection')
        async with self.registry.serving(60):
            status, body = await route_fixture.call_recommendations(self.app, {'source': 'loadtest'})
            self.assertEqual(status, 200)
            self.assertIs(body['is_fallback'], True)
            self.assertEqual(body['fallback_reason'], 'bundle_unavailable')
            self.assertGreater(len(body['recommendations']), 0)
            self.path.write_bytes(self.valid_bytes)
            self.assertTrue(await self.registry.refresh())
            status, body = await route_fixture.call_recommendations(self.app, {'source': 'loadtest'})
            self.assertEqual(status, 200)
            self.assertIs(body['is_fallback'], False)
            self.assertEqual(body['ranking_mode'], 'cart_recent_purchase_popularity')
            self.assertIsNone(body['ranker_version'])
            self.assertEqual((body['candidate_count'], body['feature_count']), (100, 18))
        self.predictor.predict.assert_not_called()

    async def test_screen_without_relations_keeps_direct_interest_not_popular_filler(self):
        for seed in self.relations:
            self.relations[seed] = []
        async with self.registry.serving(60):
            status, body = await route_fixture.call_recommendations(self.app, {
                'source': 'web', 'page': 'home', 'raw_session_id': 'fixture-browser',
            })
            self.assertEqual(status, 200)
            self.assertFalse(body['is_fallback'])
            self.assertEqual(body['recommendation_basis'], 'personalized')
            self.assertEqual(body['recommendations'], ['3', '2'])
            self.assertTrue(all(item['personalization_sources'] == ['session_interest']
                                and item['related_product_ids'] == [] for item in body['items']))
            self.assertNotIn('fallback_reason', body)
            # Replay/load measurements retain their original ranking contract.
            _, measured = await route_fixture.call_recommendations(self.app, {
                'source': 'loadtest', 'page': 'home', 'raw_session_id': 'fixture-browser',
            })
            self.assertEqual(len(measured['recommendations']), 10)
            self.assertEqual(measured['recommendation_basis'], 'ranked')

    async def test_screen_without_remaining_personal_evidence_is_empty_success(self):
        for seed in self.relations:
            self.relations[seed] = []
        self.snapshot['browser_purchases'] = [2, 3]
        async with self.registry.serving(60):
            status, body = await route_fixture.call_recommendations(self.app, {
                'source': 'web', 'page': 'home', 'raw_session_id': 'fixture-browser',
            })
            self.assertEqual(status, 200)
            self.assertFalse(body['is_fallback'])
            self.assertEqual(body['recommendation_basis'], 'personalized')
            self.assertEqual(body['recommendations'], [])
            self.assertEqual(body['items'], [])
            self.assertNotIn('fallback_reason', body)

    async def test_incompatible_refresh_keeps_the_verified_bundle_for_pinned_and_new_requests(self):
        async with self.registry.serving(60):
            pinned = self.registry.pin()
            self.version = replace(self.version, rec_model_version='fixture-other',
                                   retriever_version='other-relation')
            self.assertFalse(await self.registry.refresh())
            self.assertIs(self.registry.pin(), pinned)
            status, body = await route_fixture.call_recommendations(self.app, {'source': 'loadtest'})
            self.assertEqual(status, 200)
            self.assertIs(body['is_fallback'], False)
            self.assertEqual(body['rec_model_version'], 'fixture-rec')
            self.assertEqual(body['retriever_version'], 'fixture-cf')
            self.assertEqual(body['ranking_mode'], 'cart_recent_purchase_popularity')
