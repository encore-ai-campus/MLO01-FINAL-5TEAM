"""Registration coverage is an explicit audit, not a prerequisite for unrelated releases."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml
from test_release import ci, detect_changes, persist_scope, receipt, release

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'config'))
import gitops_check
import pending_cd

LIVE = 'live-redis-consumer'


class ScopedRegistration(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CD_GITOPS_ENABLED='true', CD_STREAM_ENABLED='true',
                                     CD_GITOPS_IMAGE_APPS='backend,frontend,cart-worker,redis-consumer,airflow,airflow-task-release'))
        self.docs = list(yaml.safe_load_all((release.HERE / 'gitops-main.yaml').read_bytes()))
        self.backend = next(x for x in self.docs if x['metadata']['name'] == 'backend')
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.mapping = self.repo / 'migration/ownership/sources.yaml'
        self.mapping.parent.mkdir(parents=True)
        for name in ('frontend', 'future-app'):
            directory = self.repo / 'apps' / name
            directory.mkdir(parents=True)
            (directory / 'kustomization.yaml').write_text('resources: []')
        self.mapping.write_text(yaml.safe_dump({'applications': {
            'frontend': 'apps/frontend', 'future-app': 'apps/future-app'}}))

    def test_ordinary_ci_ignores_unrelated_registration(self):
        with patch.object(ci, 'checkout_revision', return_value='a'*40):
            _, apps = ci._validated_gitops_checkout(self.repo)
        self.assertEqual(apps, {'frontend': 'apps/frontend'})
        plan = detect_changes.plan(['web/store/models.py'], detect_changes.load_rules(), gitops_apps=apps)
        self.assertEqual(plan['ci']['builds'], {'frontend': 'web'})
        with self.assertRaises(ValueError):
            ci.validate_cutover(self.repo)

    def test_unknown_or_redirected_paths_are_not_inputs(self):
        self.mapping.write_text('applications: {frontend: apps/future-app}')
        with self.assertRaises(ValueError):
            ci.build_sources(self.repo)

    def test_app_scope_and_required_inputs(self):
        apps = {n: 'apps/' + n for n in ['frontend', 'backend', 'airflow', 'cart-worker', 'live-decision', LIVE]}
        def picked(path):
            plan = detect_changes.plan([path], detect_changes.load_rules(), gitops_apps=apps)
            return set(gitops_check.selected_sources(plan, apps))
        self.assertEqual(picked('web/store/models.py'), {'frontend', 'cart-worker'})
        self.assertEqual(picked('data-pipeline/data06/live_decision.py'), {'live-decision'})
        self.assertIn('airflow', picked('web/recommendation_api/Dockerfile'))

    def test_registered_service_continues_without_other_apps(self):
        candidate = dict(receipt('frontend', 'backend'), gitops_revision='b'*40)
        plan = release.build_plan(candidate, feedback=False)
        with patch.object(release.yaml, 'safe_load_all', return_value=[self.backend]):
            out = release.preview(plan)['applications']
        self.assertEqual(out['backend']['path'], 'apps/backend')
        self.assertEqual(out['backend']['action'], 'sync')
        self.assertEqual(out['frontend']['action'], 'hold-cutover')
        self.assertEqual(out['cart-worker']['action'], 'hold-cutover')

    def test_unsafe_selected_app_never_syncs(self):
        self.backend['spec']['source']['targetRevision'] = 'dev'
        for docs in ([self.backend], [self.backend, self.backend]):
            plan = release.build_plan(dict(receipt('backend'), gitops_revision='b'*40), feedback=False)
            with patch.object(release.yaml, 'safe_load_all', return_value=docs):
                self.assertEqual(release.preview(plan)['applications']['backend']['action'], 'hold-cutover')

    def test_missing_source_is_subtractive_and_bound_to_the_pending_ticket(self):
        candidate = dict(receipt('frontend', 'backend'), gitops_revision='b'*40,
                         gitops_missing_sources=['cart-worker', 'frontend'])
        record = pending_cd.make_record(json.dumps(candidate), 1, 123)
        self.assertEqual(pending_cd.intents(record['candidate']), ({'api': {'backend'}}, set()))
        plan = release.preview(release.build_plan(candidate, feedback=False))
        self.assertEqual(pending_cd.discord_approval.approval_fields(plan)[1], 'backend')
        record['candidate']['gitops_missing_sources'] = []
        with self.assertRaises(ValueError):
            pending_cd.validate(record)
        for bad in ('frontend', ['unknown'], ['backend', 'backend']):
            with self.assertRaises(ValueError):
                pending_cd.intents(dict(candidate, gitops_missing_sources=bad))

    def test_runtime_mount_scope_keeps_unknown_selected_code_blocked(self):
        import runtime_code
        rules = {'externalConfigMaps': {'runtimeMounts': ['unknown-code']}}
        volume = {'configMap': {'name': 'unknown-code'}}
        doc = {'spec': {'template': {'spec': {'volumes': [volume]}}}}
        with self.assertRaisesRegex(ValueError, 'unreviewed runtime'):
            runtime_code.bindings({'backend': [doc]}, rules, scoped=True)
        self.assertEqual(runtime_code.bindings({'backend': [{}]}, rules, scoped=True), {})
        with self.assertRaisesRegex(ValueError, 'inventory differs'):
            runtime_code.bindings({'backend': [{}]}, rules)

    def test_empty_plan_stops_before_approval(self):
        candidate = dict(receipt('backend'), gitops_revision='b'*40)
        plan = release.build_plan(candidate, feedback=False)
        with patch.object(release.yaml, 'safe_load_all', return_value=[]):
            release.preview(plan)
        text = json.dumps(candidate)
        record = pending_cd.make_record(text, 7, 100)
        pending_cd.atomic_write(self.repo / pending_cd.PENDING, record)
        (self.repo / 'candidate.json').write_text(text)
        pending_cd.atomic_write(self.repo / 'plan.json', plan)
        with patch.object(pending_cd, 'dev', return_value=candidate['commit']), \
                patch.object(pending_cd, 'revision', return_value=candidate['commit']):
            self.assertEqual(pending_cd.prepare(self.repo, self.repo, 101), 3)
        self.assertFalse((self.repo / pending_cd.TICKET).exists())
        self.assertEqual(pending_cd.read(self.repo / pending_cd.PENDING)['state'], 'review')

    def test_missing_airflow_registration_holds_pair_only(self):
        candidate = dict(receipt('airflow', 'airflow-task', 'backend'), gitops_revision='b'*40)
        docs = [d for d in self.docs if d['metadata']['name'] != 'airflow-task-release']
        with patch.object(release.yaml, 'safe_load_all', return_value=docs):
            apps = release.preview(release.build_plan(candidate, feedback=False))['applications']
        self.assertEqual(apps['backend']['action'], 'sync')
        self.assertEqual(apps['airflow']['action'], 'hold-cutover')
        self.assertEqual(apps['airflow-task-release']['action'], 'hold-cutover')

    def test_manual_consumer_keeps_its_receipt_without_vetoing_redis(self):
        candidate = dict(receipt('redis-consumer'), gitops_revision='b'*40)
        entry = candidate['images']['data06']
        entry['targets'] = ['redis-consumer', LIVE]
        persist_scope(self, candidate)
        plan = release.preview(release.build_plan(candidate, feedback=False, streams=True))
        self.assertEqual(plan['applications'][LIVE]['action'], 'hold-cutover')
        self.assertEqual(plan['applications']['redis-consumer']['action'], 'guarded')
        self.assertEqual(entry['targets'], ['redis-consumer', LIVE])
        self.assertEqual(pending_cd.discord_approval.approval_fields(plan)[1], 'redis-consumer')
