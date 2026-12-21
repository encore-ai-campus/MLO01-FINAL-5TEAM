"""Release validation uses local fixtures and client-side Kustomize only."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import check
import versions

COMPONENT = HERE / 'observed-20261217'
IMAGE = versions.REGISTRY + ':api-sha-abcdef0@sha256:' + 'a' * 64
IMAGE_ID = 'docker.io/' + versions.REGISTRY + '@sha256:' + 'a' * 64


def pod(name):
    for rules in check.read(HERE / 'contracts.yaml')['groups'].values():
        if name in rules:
            return check.workload(name, rules[name])
    raise AssertionError(name)


class ImageTests(unittest.TestCase):
    def test_conversion_worker_seed_and_ci_role(self):
        name = 'conversion-request-worker'
        spec = pod(name)
        versions.validate_images(name, spec)
        seed = spec['containers'][0]['image']
        ref = IMAGE.replace('api-sha-', 'conversion-worker-sha-')
        spec['containers'][0]['image'] = ref
        versions.validate_images(name, spec)
        for wrong in (IMAGE, seed[:-1] + '0', ref.split('@')[0]):
            with self.assertRaises(ValueError):
                spec['containers'][0]['image'] = wrong
                versions.validate_images(name, spec)

    def test_unpinned_or_wrong_role_or_registry(self):
        for image in (IMAGE.split('@')[0], IMAGE.replace('api-', 'web-'), 'other/' + IMAGE):
            with self.subTest(image=image), self.assertRaises(ValueError):
                versions.validate_images('backend', {'containers': [{'name': 'fastapi', 'image': image}]})

    def test_envoy_requires_official_repository_and_digest(self):
        for name in ('frontend', 'cloudflared'):
            spec = check.read(versions.K8S / name / 'deployment.yaml')['spec']['template']['spec']
            original = 'envoyproxy/envoy:v1.40.2@sha256:' + 'a' * 64
            spec['containers'] = [c for c in spec['containers'] if c['name'] != 'envoy']
            envoy = {'name': 'envoy', 'image': original}
            spec['containers'].append(envoy)
            with self.subTest(app=name):
                versions.validate_images(name, spec)
                for invalid in (original.split('@')[0], original.replace('envoyproxy/', 'other/')):
                    envoy['image'] = invalid
                    with self.assertRaisesRegex(ValueError, f'{name}/envoy'):
                        versions.validate_images(name, spec)

    def test_static_follows_web(self):
        spec = pod('frontend')
        spec['initContainers'][0]['image'] = IMAGE.replace('api-', 'web-')
        with self.assertRaisesRegex(ValueError, 'static'):
            versions.validate_images('frontend', spec)

    def test_driver_and_executor_must_match(self):
        for name in ('spark-decision', 'delta-loader'):
            spec = pod(name)
            spec['containers'][0]['image'] = IMAGE.replace('api-', 'spark-stream-')
            with self.assertRaisesRegex(ValueError, 'executor'):
                versions.validate_images(name, spec)

    def test_only_known_nginx_indexes_resolve_to_same_amd64_manifest(self):
        expected = 'nginx:stable-alpine@' + versions.NGINX_AMD64
        for digest in versions.NGINX_INDEXES:
            self.assertTrue(versions.same_digest(expected, 'docker.io/library/nginx@' + digest))
            self.assertFalse(versions.same_digest(expected, 'example/nginx@' + digest))
        self.assertFalse(versions.same_digest(expected, 'nginx@sha256:' + 'b' * 64))

    def test_training_release_requires_matching_commit_digest_and_cutoff(self):
        maps = {d['metadata']['name']: d['data'] for path in ('components.yaml', 'worker-release.yaml')
                for d in check.documents(versions.K8S / 'airflow' / path) if d['kind'] == 'ConfigMap'}
        check.check_airflow(maps)
        release = maps['airflow-worker-release']
        for obj, key, bad in ((release, 'gitCommit', '0' * 40),
                              (release, 'image', release['image'].split('@')[0]),
                              (maps['airflow-config'], 'ML_TRAINING_GIT_COMMIT', 'f' * 40),
                              (maps['airflow-training'], 'ML_SHARED_QUALITY_CHECKER_ROOT', '/tmp/old'),
                              (maps['airflow-training'], 'ML_REQUIRE_CUTOFF_MANIFESTS', '0')):
            original = obj[key]
            obj[key] = bad
            with self.subTest(key=key), self.assertRaises(check.ConfigError):
                check.check_airflow(maps)
            obj[key] = original

    def test_snapshot_flags_old_exclusions_and_patch_paths_separately(self):
        spec = check.read(HERE.parent / 'argocd/apps/airflow.yaml')['spec']
        app = {'ignore': spec['ignoreDifferences'], 'syncOptions': spec['syncPolicy']['syncOptions'],
               'patches': [{'target': {'name': 'airflow-worker-release', 'kind': 'ConfigMap'},
                            'paths': ['/data/image', '/data/gitCommit']},
                           {'target': {'name': 'airflow', 'kind': 'Deployment'},
                            'paths': ['/spec/template/spec/containers/0/image']}]}
        self.assertEqual(versions.airflow_override_warnings(app), [])
        app['ignore'][0]['jsonPointers'].append('/data/ML_TRAINING_GIT_COMMIT')
        for name, key in (('airflow-executor', 'pod_template_file.yaml'),
                          ('airflow-training', 'ML_REQUIRE_CUTOFF_MANIFESTS')):
            app['patches'].append({'target': {'kind': 'ConfigMap', 'name': name}, 'paths': ['/data/' + key]})
        warnings = versions.airflow_override_warnings(app)
        self.assertEqual(len(warnings), 3)
        for clue in ('ignoreDifferences', 'airflow-executor', 'airflow-training'):
            self.assertIn(clue, ' '.join(warnings))

    def test_each_replica_is_required(self):
        name = 'backend'
        refs = {'fastapi': IMAGE}
        deployment = {'replicas': 2, 'containers': {'fastapi': {'image': IMAGE.split('@')[0]}}}
        status = {'default/Pod/' + k: {'phase': 'Running', 'owners': ['backend-aabb'],
                                      'images': {'fastapi': ['tag', IMAGE_ID, True, 0]}} for k in ('a', 'b')}
        snapshot = {'inventory': {'default/Deployment/backend': deployment}, 'status': status}
        self.assertEqual(versions.compare_deployment(name, refs, snapshot), 2)
        status['default/Pod/b']['images']['fastapi'][1] = IMAGE_ID[:-1] + 'b'
        with self.assertRaisesRegex(ValueError, 'different image'):
            versions.compare_deployment(name, refs, snapshot)
        del status['default/Pod/b']
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            versions.compare_deployment(name, refs, snapshot)

    def test_latest_successful_named_job(self):
        prefix = 'default/Job/event-replay-'
        snapshot = {'inventory': {prefix + 'b': {'containers': {'producer': {'image': IMAGE_ID}}}},
                    'status': {prefix + k: {'completionTime': k, 'succeeded': k != 'c'} for k in 'abc'}}
        self.assertEqual(versions.compare_job('event-replay', {'producer': IMAGE}, snapshot), 'event-replay-b')

    def test_snapshot_only_feedback_is_reported_until_its_manifest_exists(self):
        from unittest.mock import patch

        name = 'feedback-bronze-1216'
        snapshot = {'inventory': {
            'default/Deployment/' + name: {'volumes': {'source': {'name': 'feedback-code'}}},
            'default/ConfigMap/feedback-code': {'keys': ['feedback.py']},
        }}
        with patch('builtins.print') as report:
            self.assertEqual(versions.compare_bindings([], snapshot, absent_optional={name}), [])
            report.assert_called_once_with(name, 'snapshot only, optional manifest missing. Unverified code mounts:', 1)
        with self.assertRaisesRegex(ValueError, 'bindings'):
            versions.compare_bindings([], snapshot)

    def test_code_mount_must_be_immutable_and_match(self):
        patch = check.documents(COMPONENT / 'bindings.yaml')[0]
        cm = patch['spec']['template']['spec']['volumes'][0]['configMap']['name']
        obj = {'replicas': 2, 'volumes': {'screen-live-clock': {'name': cm}},
               'containers': {'django': {'mounts': {'/app/store/replay_clock.py':
                                                    ['screen-live-clock', 'replay_clock.py', True]}}}}
        mapping = {'immutable': True, 'keys': ['replay_clock.py']}
        snapshot = {'inventory': {'default/Deployment/frontend': obj, 'default/ConfigMap/' + cm: mapping}}
        self.assertEqual(versions.compare_bindings([patch], snapshot), ['frontend'])
        with self.assertRaisesRegex(ValueError, 'bindings'):
            versions.compare_bindings([], snapshot)
        mapping['immutable'] = False
        with self.assertRaisesRegex(ValueError, 'mutable'):
            versions.compare_bindings([patch], snapshot)


@unittest.skipUnless(shutil.which('kubectl'), 'local kubectl kustomize required')
class RenderTests(unittest.TestCase):
    def render(self, path):
        output = subprocess.check_output(['kubectl', 'kustomize', str(path)])
        return {doc['metadata']['name']: doc for doc in yaml.safe_load_all(output) if doc['kind'] == 'Deployment'}

    def test_observed_component_is_opt_in(self):
        patches = check.documents(COMPONENT / 'bindings.yaml')
        names = {doc['metadata']['name'] for doc in patches}
        self.assertEqual(names, {'frontend', 'redis-consumer', 'spark-decision', 'delta-loader',
                                 'conversion-request-worker'})
        groups = check.read(HERE / 'contracts.yaml')['groups']
        docs = [doc for group in groups.values() for name, rule in group.items() if name in names
                for doc in check.documents(versions.K8S / rule['file'])
                if doc['kind'] == 'Deployment' and doc['metadata']['name'] == name]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            shutil.copytree(COMPONENT, path / 'observed')
            (path / 'workloads.yaml').write_text(yaml.safe_dump_all(docs), encoding='utf8')
            (path / 'kustomization.yaml').write_text(
                'resources: [workloads.yaml]\ncomponents: [observed]\n', encoding='utf8')
            result = self.render(path)
        self.assertEqual(result.keys(), names)
        for name, doc in result.items():
            spec = doc['spec']['template']['spec']
            versions.validate_images(name, spec)
            if name in ('spark-decision', 'delta-loader', 'redis-consumer'):
                container = spec['containers'][0]
                refs = [e['valueFrom']['configMapKeyRef'] for e in container['env']
                        if 'configMapKeyRef' in e.get('valueFrom', {})]
                run = [ref for ref in refs if ref['name'] == 'nov-full-20261212-run']
                self.assertEqual(len(run), 6)
                self.assertFalse(any(ref.get('optional') for ref in run))
                if name == 'redis-consumer':
                    self.assertEqual(doc['spec']['replicas'], 3)
                    self.assertEqual(spec['initContainers'][0]['name'], 'provide-prometheus-client')
                else:
                    limit = '4Gi' if name == 'spark-decision' else '5Gi'
                    self.assertEqual(container['resources']['limits']['memory'], limit)
        self.assertNotIn('screen-live-clock', {v['name'] for v in pod('frontend')['volumes']})

    def test_new_release_replaces_old_digest_including_static_copy(self):
        for name, role in [('frontend', 'web'), ('backend', 'api')]:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                path = Path(folder)
                shutil.copytree(versions.K8S / name, path / 'app')
                new = versions.REGISTRY + ':' + role + '-sha-abcdef0'
                (path / 'kustomization.yaml').write_text(yaml.safe_dump({
                    'resources': ['app'], 'images': [{'name': versions.REGISTRY, 'newTag': new.split(':')[1]}]
                }), encoding='utf8')
                spec = self.render(path)[name]['spec']['template']['spec']
                original = self.render(path / 'app')[name]['spec']['template']['spec']
                def images(pod_spec):
                    return {c['name']: c['image']
                            for c in pod_spec.get('initContainers', []) + pod_spec['containers']}

                expected = images(original)
                targets = ('copy-static', 'django') if name == 'frontend' else ('fastapi',)
                for container in targets:
                    self.assertIn(container, expected)
                    expected[container] = new
                self.assertEqual(images(spec), expected)
