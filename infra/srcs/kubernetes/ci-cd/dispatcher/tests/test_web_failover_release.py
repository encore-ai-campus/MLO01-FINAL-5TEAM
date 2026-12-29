"""Validate configuration-only releases without contacting an Argo CD server."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from test_release import ARGO, SHA, application, ci, detect_changes, release
import rollout
import success


class WebFailoverRelease(unittest.TestCase):
    def test_yaml_only_release_preserves_app_overrides(self):
        changes = ['frontend/config/envoy.yaml', 'frontend/service-headless.yaml', 'frontend/pdb.yaml',
                   'backend/service-headless.yaml', 'backend/pdb.yaml', 'cloudflared/kustomization.yaml',
                   'cloudflared/config/envoy.yaml']
        source = detect_changes.plan([detect_changes.K8S + f for f in changes], detect_changes.load_rules())
        self.assertFalse(source['ci']['builds'])
        self.assertEqual(source['cd_candidates']['manifests'], ['backend', 'cloudflared', 'frontend'])
        source.update(head=SHA, base='b' * 40, tags={})
        candidate = ci.candidate(source, {}, True)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ('frontend', 'backend', 'cloudflared'):
                (root / name).mkdir()
            for name in ('frontend', 'backend'):
                (root / name / 'kustomization.yaml').touch()
            with patch.object(release, 'K8S', root):
                manual = release.preview(release.build_plan(candidate, feedback=False))
                self.assertEqual(manual['manual_manifests'], ['cloudflared'])
                self.assertNotIn('cloudflared', manual['applications'])
                (root / 'cloudflared/kustomization.yaml').touch()
                plan = release.preview(release.build_plan(candidate, feedback=False))
        self.assertEqual(plan['manual_manifests'], [])
        self.assertEqual(list(plan['applications']), ['backend', 'frontend', 'cloudflared'])
        for app, item in plan['applications'].items():
            self.assertEqual(item['images'], {})
            live = application(app)
            live['spec']['source']['kustomize'] = {'patches': [{'existing': 'override'}]}
            self.assertEqual(release.validate_live(plan, app, live, finished=True), [])
        self.assertIsNone(yaml.safe_load((ARGO / 'apps/cloudflared.yaml').read_bytes())['spec'].get('syncPolicy', {}).get('automated'))

    def test_cloudflared_checks_each_rendered_image_and_readiness(self):
        images = {n: n + '@sha256:' + digit * 64 for n, digit in [('cloudflared', 'a'), ('envoy', 'b')]}
        spec = dict(containers=[dict(name=n, image=ref) for n, ref in images.items()])
        document = dict(kind='Deployment', metadata={'name': 'cloudflared'}, spec=dict(template={'spec': spec}))
        with patch.object(rollout, 'remote', return_value=yaml.safe_dump(document)) as remote:
            self.assertEqual(rollout.rendered_images('cloudflared', SHA), images)
            remote.assert_called_once_with('argocd', 'app', 'manifests', 'cloudflared', '--revision', SHA)
        statuses = [dict(name=n, imageID=ref, ready=True) for n, ref in images.items()]
        deploy = dict(document, spec=dict(document['spec'], replicas=1, selector={'matchLabels': {'app': 'cloudflared'}}),
                      metadata=dict(name='cloudflared', uid='tunnel-id', generation=1),
                      status=dict(observedGeneration=1, updatedReplicas=1, availableReplicas=1, readyReplicas=1))
        pods = {'items': [dict(metadata={}, spec=spec, status=dict(
            phase='Running', conditions=[dict(type='Ready', status='True')], containerStatuses=statuses))]}

        owner = dict(controller=True, kind='Deployment', uid='tunnel-id')
        rs = dict(metadata=dict(name='tunnel-rs', ownerReferences=[owner]),
                  spec=dict(replicas=1, template=dict(spec=spec)), status=dict(replicas=1))

        def inspect():
            with patch.object(rollout, 'get', side_effect=[deploy, pods, dict(items=[rs])]), \
                    patch.object(rollout, 'audit'):
                return rollout.inspect_deploy('cloudflared', 'cloudflared', None, desired=images)

        self.assertEqual(inspect()[0], images)
        statuses[1]['imageID'] = images['cloudflared']
        with self.assertRaisesRegex(RuntimeError, 'runtime digest mismatch'):
            inspect()
        statuses[1].update(imageID=images['envoy'], ready=False)
        with self.assertRaisesRegex(RuntimeError, 'container not ready'):
            inspect()

    def test_public_tunnel_images_do_not_enter_ci_image_ledger(self):
        candidate = dict(schema=1, commit=SHA, images={})
        plan = dict(commit=SHA, applications={'cloudflared': {'action': 'sync', 'images': {}}})
        events = [dict(event='candidate', revision=SHA)]
        with self.assertRaisesRegex(ValueError, 'Incomplete verification'):
            success.deployed(candidate, plan, events)
        events.append(dict(event='verified', app='cloudflared', state={'cloudflared': {'envoy': 'public'}}))
        self.assertEqual(success.deployed(candidate, plan, events), {})
