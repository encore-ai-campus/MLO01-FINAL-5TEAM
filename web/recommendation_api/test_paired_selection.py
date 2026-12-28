"""Verify model and evaluated ranking choice move as one immutable request bundle."""
from dataclasses import replace
from hashlib import sha256
import io
import json
import os
import unittest
from unittest.mock import Mock, patch

from bundle_storage import BundleStorage
from online_ranking import prepare_ranking_assets
from request_bundle import BundleUnavailable, RequestBundles
from serving_runtime import _read_components
from test_ranking_selection import SelectionFixture


def encoded(value):
    return json.dumps(value, sort_keys=True).encode()


class PairedSelectionTests(SelectionFixture, unittest.TestCase):
    def setUp(self):
        self.prepare_fixture()

    def bundled(self, *, version=None, decision='recommend_hybrid'):
        version = version or self.version
        comparison = encoded({'scope': 'synthetic_loader_probe', 'version': version.rec_model_version})
        selection = {**self.selection, 'rec_model_version': version.rec_model_version,
                     'decision': decision, 'mode': 'rules' if decision == 'keep_rules' else 'hybrid',
                     'ranking_mode': 'cart_recent_purchase_popularity' if decision == 'keep_rules'
                                     else 'protected_interest_then_lightgbm',
                     'comparison_sha256': sha256(comparison).hexdigest()}
        return {**self.components, 'serving-selection.json': encoded(selection),
                'ranking-comparison.json': comparison}

    def test_bundled_choice_ignores_invalid_bootstrap_paths_and_hashes(self):
        with patch.dict(os.environ, {'REC_RANKING_SELECTION_FILE': '/missing',
                                     'REC_RANKING_SELECTION_SHA256': 'bad',
                                     'REC_LEGACY_SELECTION_MODEL_VERSION': 'different'}):
            assets = prepare_ranking_assets(self.bundled(), version=self.version)
        self.assertEqual(assets.selection['decision'], 'recommend_hybrid')

    def test_old_production_loads_only_with_explicit_bootstrap_version(self):
        self.assertEqual(self.prepare().selection['decision'], 'keep_rules')
        for allowed in ['', 'another-model']:
            with self.subTest(allowed=allowed), patch.dict(os.environ, {
                'REC_LEGACY_SELECTION_MODEL_VERSION': allowed,
            }):
                with self.assertRaisesRegex(ValueError, 'explicit legacy model version'):
                    self.prepare()

    def test_new_version_cannot_reuse_bootstrap_even_with_identical_model_bytes(self):
        new_version = replace(self.version, rec_model_version='new-version-same-bytes')
        with self.assertRaisesRegex(ValueError, 'bundled selection'):
            prepare_ranking_assets(self.components, version=new_version)

    def test_bundle_rejects_choice_for_another_deployment_or_comparison(self):
        for field in ['rec_model_version', 'comparison_sha256']:
            with self.subTest(field=field):
                components = self.bundled()
                choice = json.loads(components['serving-selection.json'])
                choice[field] = 'another-model' if field == 'rec_model_version' else 'f' * 64
                components['serving-selection.json'] = encoded(choice)
                with self.assertRaisesRegex(ValueError, 'Invalid bundled ranking selection'):
                    prepare_ranking_assets(components, version=self.version)
        components = self.bundled()
        components.pop('ranking-comparison.json')
        with self.assertRaisesRegex(ValueError, 'Invalid bundled ranking selection'):
            prepare_ranking_assets(components, version=self.version)


class PairedRefreshFixture(SelectionFixture):
    async def asyncSetUp(self):
        self.prepare_fixture()
        self.objects = {}
        client = Mock()
        client.get_object.side_effect = lambda **kw: {'Body': io.BytesIO(self.objects[kw['Key']])}
        self.store = BundleStorage(client, 'fixture')
        self.registry = RequestBundles('current.json', self.objects.__getitem__,
            lambda version, raw: prepare_ranking_assets(_read_components(self.store, version, raw), version=version))

    def publish(self, name, decision, *, wrong=None):
        components = dict(self.components)
        components['ranker.txt'] += name.encode()
        version = replace(self.version, rec_model_version=name,
                          ranker_version=sha256(components['ranker.txt']).hexdigest())
        comparison = encoded({'scope': 'synthetic_loader_probe', 'version': name})
        choice = {**self.selection, 'rec_model_version': name, 'decision': decision,
                  'mode': 'rules' if decision == 'keep_rules' else 'hybrid',
                  'ranking_mode': 'cart_recent_purchase_popularity' if decision == 'keep_rules'
                                  else 'protected_interest_then_lightgbm',
                  'comparison_sha256': sha256(comparison).hexdigest(),
                  'model_sha256': version.ranker_version}
        if wrong in ('model_sha256', 'policy_sha256'):
            choice[wrong] = 'e' * 64
        elif wrong == 'retriever_version':
            choice[wrong] = 'other-cf'
        components.update({'serving-selection.json': encoded(choice), 'ranking-comparison.json': comparison})
        if wrong == 'missing_comparison':
            components.pop('ranking-comparison.json')
        settings = {key: getattr(version, key) for key in (
            'retriever_version', 'ranker_version', 'feature_schema_version', 'policy_version')}
        manifest = encoded({'settings': settings,
                            'checksums': {key: sha256(raw).hexdigest() for key, raw in components.items()}})
        for key, raw in components.items():
            self.objects[name + '/' + key] = raw
        if wrong == 'component_checksum':
            self.objects[name + '/serving-selection.json'] += b'corrupt'
        key = name + '/manifest.json'
        self.objects[key] = manifest
        pointer = encoded({'mlflow_model': 'rec_recommendation', 'rec_model_version': name,
                           'bundle_key': key, 'bundle_sha256': sha256(manifest).hexdigest(), 'settings': settings})
        self.objects['current.json'] = pointer
        return pointer


class PairedRefreshTests(PairedRefreshFixture, unittest.IsolatedAsyncioTestCase):
    async def test_rules_to_hybrid_switch_keeps_inflight_request_on_original_pair(self):
        old_pointer = self.publish('rec-A', 'keep_rules')
        async with self.registry.serving(60):
            inflight = self.registry.pin()
            self.publish('rec-B', 'recommend_hybrid')
            self.assertTrue(await self.registry.refresh())
            current = self.registry.pin()
            self.assertEqual((inflight.version.rec_model_version, inflight.assets.selection['decision']),
                             ('rec-A', 'keep_rules'))
            self.assertEqual((current.version.rec_model_version, current.assets.selection['decision']),
                             ('rec-B', 'recommend_hybrid'))
            self.assertIsNot(inflight.assets, current.assets)
            self.objects['current.json'] = old_pointer
            self.assertTrue(await self.registry.refresh())
            self.assertEqual(self.registry.pin().assets.selection['decision'], 'keep_rules')

    async def test_bad_new_pair_never_replaces_previous_verified_bundle(self):
        self.publish('rec-A', 'keep_rules')
        async with self.registry.serving(60):
            inflight = self.registry.pin()
            for wrong in ['model_sha256', 'policy_sha256', 'retriever_version',
                          'component_checksum', 'missing_comparison']:
                with self.subTest(wrong=wrong):
                    self.publish('rec-B', 'recommend_hybrid', wrong=wrong)
                    self.assertFalse(await self.registry.refresh())
                    self.assertIs(self.registry.pin(), inflight)
