"""Exercise the manual GitOps handover with synthetic snapshots only."""
import base64
from copy import deepcopy
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

from test_release import release
import gitops_cutover as cutover


class Cutover(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.targets = cutover.registrations()
        cls.repo = dict(repo=release.GITOPS_URL, project='default', type='git',
                        connectionState={'status': 'Successful'})
        cls.rev = 'b' * 40

    def snapshot(self, manifest):
        app = deepcopy(manifest)
        app['metadata'].update(uid='fixture', resourceVersion='82')
        app['status'] = dict(health={'status': 'Healthy'}, sync=dict(
            status='Synced', revision=self.rev, comparedTo={'source': deepcopy(app['spec']['source'])}))
        return app

    def test_repository_generator(self):
        spec = cutover.repository()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'kustomization.yaml').write_text(yaml.safe_dump(spec))
            cmd = ['kubectl', 'kustomize', str(root)]
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            (root / 'read-token').write_bytes(b'offline-test')
            secret = yaml.safe_load(subprocess.check_output(cmd))
        self.assertEqual(secret['kind'], 'Secret')
        self.assertEqual(secret['metadata']['name'], 'team5-gitops-read')
        self.assertEqual(secret['metadata']['namespace'], 'argocd')
        self.assertEqual(secret['metadata']['labels']['argocd.argoproj.io/secret-type'], 'repository')
        data = {k: base64.b64decode(v).decode() for k, v in secret['data'].items()}
        self.assertEqual(data, dict(password='offline-test', type='git', username='x-access-token',
                                    url=release.GITOPS_URL, project='default'))

    def test_staged_then_enabled_one_application_at_a_time(self):
        self.assertEqual(len(self.targets), 14)
        for name, target in self.targets.items():
            with self.subTest(name=name):
                manual = cutover.operation('stage', target, {}, self.repo)
                self.assertNotIn('automated', manual['spec']['syncPolicy'])
                self.assertEqual(manual['spec']['source'], target['spec']['source'])
                with self.assertRaises(ValueError):
                    cutover.operation('enable', target, {}, self.repo, self.rev)
                app = self.snapshot(manual)
                patch = cutover.operation('enable', target, {name: app}, self.repo, self.rev)
                self.assertEqual([p['op'] for p in patch], ['test', 'test', 'add'])
                self.assertEqual([p['value'] for p in patch[:2]], ['fixture', '82'])
                self.assertEqual(patch[-1]['path'], '/spec/syncPolicy/automated')
                app['spec']['syncPolicy']['automated'] = patch[-1]['value']
                self.assertEqual(app['spec'], target['spec'])
                release.gitops_source(app, name)

    def test_source_transition_never_includes_sync(self):
        name = 'cloudflared'
        live = self.snapshot(yaml.safe_load(release.application_file(name).read_bytes()))
        patch = cutover.operation('stage', self.targets[name], {name: live}, self.repo)
        self.assertEqual([p['path'] for p in patch], ['/metadata/uid', '/metadata/resourceVersion',
                                                     '/spec/source', '/spec/syncPolicy'])
        self.assertEqual(patch[2]['value'], self.targets[name]['spec']['source'])
        self.assertEqual(patch[3]['value'], {'syncOptions': ['FailOnSharedResource=true']})
        for policy in ({'automated': {}}, {'automated': {'prune': True}},
                       {'syncOptions': ['RespectIgnoreDifferences=true']}):
            live['spec']['syncPolicy'] = policy
            with self.assertRaises(ValueError):
                cutover.operation('stage', self.targets[name], {name: live}, self.repo)
        live['spec'].pop('syncPolicy')
        for key in ('images', 'patches'):
            live['spec']['source']['kustomize'] = {key: ['private-override']}
            with self.assertRaisesRegex(ValueError, 'overrides') as err:
                cutover.operation('stage', self.targets[name], {name: live}, self.repo)
            self.assertNotIn('private-override', str(err.exception))

    def test_block_unverified_connection_or_status(self):
        target = self.targets['frontend']
        for change in [dict(repo='other'), dict(project='other'), dict(insecure=True),
                       dict(connectionState={'status': 'Failed'}), dict(type='helm')]:
            with self.assertRaises(ValueError):
                cutover.operation('stage', target, {}, self.repo | change)
        manual = cutover.operation('stage', target, {}, self.repo)
        for key, value in [('operation', {'sync': {}}), ('metadata.ownerReferences', [{}]),
                           ('metadata.deletionTimestamp', 'now'), ('status.sync.status', 'OutOfSync'),
                           ('status.health.status', 'Progressing'), ('status.conditions', [{'type': 'ComparisonError'}]),
                           ('status.sync.revision', 'a'*40), ('status.sync.comparedTo.source', {}),
                           ('status.operationState', {'phase': 'Running'}), ('spec.ignoreDifferences', [{}]),
                           ('spec.sources', [{}]), ('spec.destination.namespace', 'other')]:
            app = self.snapshot(manual)
            node = app
            for part in key.split('.')[:-1]:
                node = node[part]
            node[key.split('.')[-1]] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                cutover.operation('enable', target, {'frontend': app}, self.repo, self.rev)

    def test_duplicate_incomplete_or_conflicting_ownership(self):
        app = self.targets['frontend']
        for rows, meta in [([app, app], {}), ([], {'continue': 'next'})]:
            with self.assertRaises(ValueError):
                cutover.inventory(dict(kind='List', metadata=meta, items=rows))
        with self.assertRaisesRegex(ValueError, 'spark-ownership'):
            cutover.operation('stage', self.targets['spark-nov-full'], {'spark-decision': {}}, self.repo)
