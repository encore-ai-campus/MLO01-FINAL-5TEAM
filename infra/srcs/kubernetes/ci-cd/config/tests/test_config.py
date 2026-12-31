"""All fixtures are local. No cluster client configuration or secrets are needed."""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'argocd'))
import check
from airflow_release import release_patch


def run_config():
    return {'kind': 'ConfigMap', 'metadata': {'name': 'run-b-config'}, 'data': {
        'RUN_ID': 'run-b', 'ACTION_TOPIC': 'actions', 'REFINED_TOPIC': 'refined',
        'DATA06_REPLAY_SPEED': '10', check.RETENTION: '10800',
        check.OFFSET: '{"actions":{"0":8,"1":9},"refined":{"0":0,"1":5}}',
    }}


class ContractTests(unittest.TestCase):
    def test_repository_contracts(self):
        inventory = check.read(HERE / 'contracts.yaml')['secrets']
        for group in check.GROUPS:
            with self.subTest(group=group):
                check.check(group, inventory=inventory)

    def test_airflow_preserves_only_replay_storage_and_approved_inputs(self):
        app = check.read(HERE.parent / 'argocd/apps/airflow.yaml')
        rules = app['spec']['ignoreDifferences']
        self.assertEqual({r['name']: set(r['jsonPointers']) for r in rules}, {
            'airflow-config': {'/data/ML_RETRAINING_OUTPUT_ROOT'},
            'airflow-training': {
                '/data/REPLAY_RUN_ID', '/data/REPLAY_FIRST_CUTOFF_UTC', '/data/REPLAY_INTERVAL_HOURS',
                '/data/ML_RECOMMENDATION_INPUT_MANIFEST', '/data/ML_RECOMMENDATION_INPUT_SHA256',
                '/data/ML_CONVERSION_RUN_SPEC', '/data/ML_CONVERSION_SAMPLES',
                '/data/ML_CONVERSION_SNAPSHOT', '/data/ML_CONVERSION_SPEC_SHA256',
                '/data/MLFLOW_EXPERIMENT_ID',
            },
        })

    def test_airflow_ci_rejects_unsafe_ignore_rules(self):
        path = HERE.parent / 'argocd/apps/airflow.yaml'
        read = check.read
        for change in (
            lambda s: s['ignoreDifferences'][0]['jsonPointers'].append('/data/ML_TRAINING_GIT_COMMIT'),
            lambda s: s['ignoreDifferences'][1]['jsonPointers'].remove('/data/REPLAY_RUN_ID'),
            lambda s: s['ignoreDifferences'][1].update(jsonPointers=['/data']),
            lambda s: s['ignoreDifferences'][1].update(namespace='other'),
            lambda s: s['ignoreDifferences'][1].update(jqPathExpressions=['.data']),
            lambda s: s['ignoreDifferences'].append({'kind': '*', 'group': '*'}),
            lambda s: s.pop('syncPolicy'),
            lambda s: s['syncPolicy']['syncOptions'].append('RespectIgnoreDifferences=false'),
        ):
            app = read(path)
            change(app['spec'])
            with self.subTest(change=change), patch.object(
                    check, 'read', side_effect=lambda file: app if file == path else read(file)), \
                    self.assertRaisesRegex(check.ConfigError, 'Airflow'):
                check.check('airflow')

    def test_missing_or_redirected_commit_binding_fails_without_kubectl(self):
        path = check.K8S / 'airflow/kustomization.yaml'
        for bad in ('missing', 'redirected', 'duplicate'):
            config = check.read(path)
            commit = next(r for r in config['replacements'] if r['source']['fieldPath'] == 'data.gitCommit')
            if bad == 'missing':
                commit['targets'].pop()
            elif bad == 'redirected':
                commit['source']['name'] = 'old-release'
            else:
                commit['targets'].append(commit['targets'][0])
            with self.subTest(bad=bad), self.assertRaisesRegex(check.ConfigError, 'Airflow'):
                check.check_worker_bindings(config)

    def test_explicit_env_cannot_disable_worker_policy(self):
        contract = check.read(HERE / 'contracts.yaml')
        name = 'airflow-task-template'
        rule = contract['groups']['airflow'][name]
        pod = check.workload(name, rule)
        pod['containers'][0]['env'].append({'name': 'ML_REQUIRE_CUTOFF_MANIFESTS', 'value': '0'})
        maps = {'airflow-config': {}, 'airflow-training': {}}
        with self.assertRaisesRegex(check.ConfigError, 'shadows training policy'):
            check.check_pod(name, rule, pod, maps, contract['secrets'])

    def test_missing_secret_key(self):
        keys = check.read(HERE / 'contracts.yaml')['secrets']
        keys['frontend-env'].remove('POSTGRES_PASSWORD')
        with self.assertRaisesRegex(check.ConfigError, 'frontend-env'):
            check.check('frontend', inventory=keys)
        # The Redis consumer only requests REDIS_URL from this Secret.
        check.check('pipeline', inventory=keys)

    def test_feedback_pipeline_contract_before_and_after_manifest_arrives(self):
        name = 'feedback-bronze-1216'
        rules = check.read(HERE / 'contracts.yaml')['groups']['pipeline']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {'onprem/pipeline-config.yaml', 'onprem/redis-consumer-run.yaml', 'delta/storage.yaml'}
            files.update(r['file'] for key, r in rules.items() if key != name)
            for file in files:
                (root / file).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(check.K8S / file, root / file)

            path = root / 'feedback/deployment.yaml'
            path.parent.mkdir()
            image = 'seonghyeonjo2/final-project:spark-stream-sha-1234567@sha256:' + 'd' * 64
            container = {'name': 'feedback', 'image': image, 'volumeMounts': [
                {'name': 'credentials', 'mountPath': '/etc/delta-credentials', 'readOnly': True}]}
            pod = {'containers': [container], 'imagePullSecrets': [{'name': 'team5-dockerhub'}],
                   'volumes': [{'name': 'credentials', 'secret': {'secretName': 'delta-rustfs-credentials',
                                'items': [{'key': 'rustfs-spark.jceks', 'path': 'rustfs-spark.jceks'}]}}]}
            doc = {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': {'name': name},
                   'spec': {'template': {'spec': pod}}}

            with patch.object(check, 'K8S', root):
                check.check('pipeline')
                path.write_text(yaml.safe_dump(doc), encoding='utf8')
                check.check('pipeline')
                for field, key, value in (
                    (doc, 'kind', 'Job'), (doc['metadata'], 'name', 'other'),
                    (container, 'name', 'driver'), (container, 'image', image.split('@')[0]),
                    (container, 'image', image.replace('spark-stream-', 'api-')),
                    (container, 'image', image.replace('sha-1234567', 'v1')),
                ):
                    with self.subTest(key=key, value=value), patch.dict(field, {key: value}):
                        path.write_text(yaml.safe_dump(doc), encoding='utf8')
                        with self.assertRaises(check.ConfigError):
                            check.check('pipeline')
                path.write_text('', encoding='utf8')
                with self.assertRaises(check.ConfigError):
                    check.check('pipeline')

    def test_plain_credentials_rejected_without_echoing_value(self):
        for key, bad_value in [('DATABASE_DSN', 'fake-value'), ('ENDPOINT', 'https://x:y@host/')]:
            with self.subTest(key=key), self.assertRaises(check.ConfigError) as err:
                check.public_values({key: bad_value}, 'testing')
            self.assertNotIn(bad_value, str(err.exception))

    def test_missing_frontend_mode_or_wrong_value(self):
        values = check.app_config('frontend')
        for value in ('', 'debug'):
            values['SCREEN_BEHAVIOR_SCOPE'] = value
            with patch.object(check, 'app_config', return_value=values), self.assertRaises(check.ConfigError):
                check.check('frontend')

    def test_legacy_hash_must_match_file(self):
        values = check.app_config('backend')
        values['REC_RANKING_SELECTION_SHA256'] = '0' * 64
        with patch.object(check, 'app_config', return_value=values), self.assertRaisesRegex(check.ConfigError, 'SHA-256'):
            check.check('backend')

    def test_secret_cannot_be_replaced_by_literal(self):
        rule = check.read(HERE / 'contracts.yaml')['groups']['pipeline']['redis-consumer']
        pod = check.workload('redis-consumer', rule)
        entries = pod['containers'][0]['env']
        entry = next(e for e in entries if e['name'] == 'DATA06_REDIS_URL')
        entry.clear()
        entry.update(name='DATA06_REDIS_URL', value='fake-value')
        with patch.object(check, 'workload', return_value=pod), self.assertRaisesRegex(check.ConfigError, 'Secret'):
            check.check('pipeline')

    def test_run_patch_only_replaces_environment_references(self):
        run = run_config()
        check.check('pipeline', run=run)
        for workload in ('redis-consumer', 'spark-decision', 'delta-loader'):
            generated = check.run_patch(workload, run)
            container, = generated['spec']['template']['spec']['containers']
            self.assertEqual(set(container), {'name', 'env'})
            self.assertEqual({v['name'] for v in container['env']}, run['data'].keys())
            for item in container['env']:
                self.assertEqual(item['valueFrom']['configMapKeyRef'],
                                 {'name': 'run-b-config', 'key': item['name'], 'optional': False})

    def test_no_sample_or_unpinned_resume(self):
        with self.assertRaises(check.ConfigError):
            check.validate_run(check.read(check.K8S / 'onprem/redis-consumer-run.yaml'), resumed=True)
        for key in (check.OFFSET, check.RETENTION):
            run = run_config()
            del run['data'][key]
            with self.assertRaises(check.ConfigError):
                check.validate_run(run, resumed=True)

    def test_mismatched_offsets_or_invalid_replay_contract_block_publish(self):
        for key, value in [
            ('DATA06_REPLAY_SPEED', 'nan'), ('DATA06_REPLAY_SPEED', '18'),
            ('ACTION_TOPIC', 'refined'), ('RUN_ID', '../b'),
            (check.OFFSET, '{"actions":{"0":8}}'),
            (check.OFFSET, '{"actions":{"0":8,"1":2},"refined":{"0":1}}'),
            (check.OFFSET, '{"actions":{"0":-2},"refined":{"0":1}}'),
            (check.OFFSET, '{"actions":{"0":true},"refined":{"0":1}}'),
        ]:
            run = run_config()
            run['data'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                check.validate_run(run, resumed=True)

    def test_different_run_for_one_driver_is_rejected(self):
        rule = check.read(HERE / 'contracts.yaml')['groups']['pipeline']['redis-consumer']
        pod = check.workload('redis-consumer', rule)
        entries = pod['containers'][0]['env']
        next(e for e in entries if e['name'] == 'RUN_ID')['valueFrom']['configMapKeyRef']['name'] = 'other'
        with patch.object(check, 'workload', return_value=pod), self.assertRaisesRegex(check.ConfigError, 'RUN_ID'):
            check.check('pipeline')

    def test_jenkins_checks_before_build(self):
        for job, group in (('frontend', 'frontend'), ('backend', 'backend'), ('ml', 'airflow')):
            script = (HERE.parent / job / 'Jenkinsfile').read_text(encoding='utf8')
            self.assertLess(script.index('config/check.sh ' + group), script.index("container('docker')"))
            self.assertLess(script.index('checkout scm'), script.index('config/check.sh'))
            if job == 'backend':
                self.assertIn('config/check.sh backend pipeline', script)


class StreamLayoutTests(unittest.TestCase):
    def setUp(self):
        import gitops_check
        self.gate = gitops_check
        self.shared, self.previous = gitops_check.external_refs.RUN_MAPS
        self.drivers = ('spark-decision', 'delta-loader')
        self.docs = {name: {'spec': {'replicas': 0}} for name in self.drivers}
        self.env = [{'name': key, 'valueFrom': {'configMapKeyRef': {'name': self.shared, 'key': key}}}
                    for key in run_config()['data']]
        self.container = dict(name='redis-consumer', env=self.env, envFrom=[dict(configMapRef=dict(name=self.shared))],
                              args=['--redis-direct', '--redis-direct-offsets', 'kafka', '--run-id', '$(RUN_ID)',
                                    '--topic', '$(ACTION_TOPIC)', '--refined-topic', '$(REFINED_TOPIC)'])
        self.docs['redis-consumer'] = dict(kind='Deployment', metadata=dict(name='redis-consumer'),
            spec=dict(replicas=3, strategy=dict(type='Recreate'), template=dict(spec=dict(containers=[self.container]))))

    def verify_binding(self, name, external):
        policy = dict(web=[], directPipeline=[], streams=[name])
        sources = self.gate.BindingSources(policy, {}, {}, external)
        rule = dict(container=self.container['name'], config={self.shared: list(run_config()['data'])})
        self.gate.bindings(name, rule, dict(containers=[self.container]), sources, set())
        env = {e['name']: e for e in self.env}
        check.check_map_keys(name, rule, env, check.PodInputs({}, {}, gitops=True))

    def test_split_run_requires_both_drivers_stopped(self):
        self.gate.stream_layout(self.docs)
        self.verify_binding('redis-consumer', {self.shared, self.previous})
        for name in self.drivers:
            for replicas in (1, None, False):
                docs = copy.deepcopy(self.docs)
                docs[name]['spec']['replicas'] = replicas
                with self.subTest(name=name, replicas=replicas), self.assertRaises(ValueError):
                    self.gate.stream_layout(docs)

    def test_original_common_source_remains_valid(self):
        for entry in self.env:
            entry['valueFrom']['configMapKeyRef']['name'] = self.previous
        self.docs['delta-loader']['spec']['replicas'] = 1
        self.gate.stream_layout(self.docs)
        for name in ('redis-consumer', *self.drivers):
            self.verify_binding(name, {self.shared, self.previous})

    def test_drivers_cannot_adopt_the_consumer_map(self):
        for name in self.drivers:
            with self.subTest(name=name), self.assertRaises(check.ConfigError):
                self.verify_binding(name, {self.shared, self.previous})

    def test_unregistered_or_unrelated_source_is_rejected(self):
        with self.assertRaises(check.ConfigError):
            self.verify_binding('redis-consumer', {self.previous})
        for entry in self.env:
            entry['valueFrom']['configMapKeyRef']['name'] = 'other'
        with self.assertRaises(check.ConfigError):
            self.verify_binding('redis-consumer', {'other'})

    def test_all_six_keys_must_share_one_source(self):
        for entry in self.env:
            ref = entry['valueFrom']['configMapKeyRef']
            with self.subTest(key=entry['name']), patch.dict(ref, name=self.previous), self.assertRaises(check.ConfigError):
                self.verify_binding('redis-consumer', {self.shared, self.previous})

    def test_group_override_and_offset_reset_are_blocked(self):
        for change in ('group', 'offset'):
            docs = copy.deepcopy(self.docs)
            consumer = docs['redis-consumer']['spec']['template']['spec']['containers'][0]
            if change == 'group':
                consumer['env'].append(dict(name='DATA06_REDIS_GROUP_ID', value='other'))
            else:
                consumer['args'][2] = 'earliest'
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.gate.stream_layout(docs)


class ReleaseTests(unittest.TestCase):
    tag_prefix = 'seonghyeonjo2/final-project:ml-train-sha-'
    image = tag_prefix + 'b' * 40 + '@sha256:' + 'c' * 64

    def setUp(self):
        self.app = check.read(HERE.parent / 'argocd/apps/airflow.yaml')
        self.app['metadata']['resourceVersion'] = '12345'
        self.source = self.app['spec']['source']
        self.release = release_patch(self.app, self.image)[1]['value']['patches'][0]
        self.patches = [
            {'target': {'kind': 'ConfigMap', 'name': 'airflow-executor'},
             'patch': json.dumps([{'op': 'add', 'path': '/metadata/labels/team', 'value': 'ml'}])},
            {'target': {'kind': 'Deployment', 'name': 'airflow'}, 'patch': 'controller'},
            self.release,
            {'target': {'kind': 'ConfigMap', 'name': 'airflow-training'},
             'patch': json.dumps([{'op': 'replace', 'path': '/data/REPLAY_RUN_ID', 'value': 'demo'}])},
        ]
        self.source['kustomize'] = {'patches': self.patches}

    def test_replace_one_of_four_patches_with_revision_guard(self):
        before = copy.deepcopy(self.app)
        new = self.tag_prefix + 'a' * 40 + '@sha256:' + 'd' * 64
        guard, edit = release_patch(self.app, new)
        self.assertEqual(guard, {'op': 'test', 'path': '/metadata/resourceVersion', 'value': '12345'})
        self.assertEqual(edit['op'], 'replace')
        self.assertEqual(edit['path'], '/spec/source/kustomize/patches/2/patch')
        self.assertEqual({op['path']: op['value'] for op in json.loads(edit['value'])},
                         {'/data/image': new, '/data/gitCommit': 'a' * 40})
        self.assertEqual(self.app, before)

    def test_upgrade_legacy_tag_patch_to_pinned_image(self):
        ops = json.loads(self.release['patch'])
        next(op for op in ops if op['path'] == '/data/image')['value'] = self.image.split('@')[0]
        self.release['patch'] = json.dumps(ops)
        _, edit = release_patch(self.app, self.image)
        values = {op['path']: op['value'] for op in json.loads(edit['value'])}
        self.assertEqual(values, {'/data/image': self.image, '/data/gitCommit': 'b' * 40})

    def test_append_without_replacing_existing_list(self):
        self.patches.remove(self.release)
        _, edit = release_patch(self.app, self.image)
        self.assertEqual(edit['path'], '/spec/source/kustomize/patches/-')
        self.assertEqual(edit['op'], 'add')
        self.source['kustomize'] = {'images': ['other']}
        self.assertEqual(release_patch(self.app, self.image)[1]['path'], '/spec/source/kustomize/patches')

    def test_conflicting_targets_or_custom_operations_rejected(self):
        self.patches.append(self.release)
        with self.assertRaises(ValueError):
            release_patch(self.app, self.image)
        self.patches.pop()
        ops = json.loads(self.release['patch'])
        ops.append({'op': 'replace', 'path': '/data/foo', 'value': 'x'})
        self.release['patch'] = json.dumps(ops)
        with self.assertRaises(ValueError):
            release_patch(self.app, self.image)

    def test_wrong_branch_or_untrusted_image_rejected(self):
        for image in (self.image + "'bad", 'other:latest', self.image[:-1],
                      self.image.split('@')[0], self.tag_prefix + 'a' * 7 + '@sha256:' + 'd' * 64):
            with self.assertRaises(ValueError):
                release_patch(self.app, image)
        self.source['targetRevision'] = 'other'
        with self.assertRaises(ValueError):
            release_patch(self.app, self.image)

@unittest.skipUnless(shutil.which('kubectl'), 'local kubectl kustomize not installed')
class RenderTests(unittest.TestCase):
    def render(self, path):
        # These directories use local resources only. Never run apply or contact the API.
        text = subprocess.check_output(['kubectl', 'kustomize', str(check.K8S / path)])
        return {d['kind'] + '/' + d['metadata']['name']: d for d in yaml.safe_load_all(text)}

    def test_runtime_maps_are_content_addressed_and_bound(self):
        for name, container in (('frontend', 'django'), ('backend', 'fastapi')):
            docs = self.render(name)
            expected = check.app_config(name)
            config, = [v for k, v in docs.items() if k.startswith('ConfigMap/' + name + '-runtime-')]
            self.assertEqual(config['data'], expected)
            pod = docs['Deployment/' + name]['spec']['template']['spec']
            app, = [c for c in pod['containers'] if c['name'] == container]
            env = {entry['name']: entry for entry in app['env']}
            mode = 'SCREEN_BEHAVIOR_SCOPE' if name == 'frontend' else 'REC_FALLBACK_LIVE_RUN_ID'
            inherited = {'REC_HOME_EXPLORATION_ENABLED', mode}
            self.assertEqual(app['envFrom'][-1], {'configMapRef': {'name': config['metadata']['name']}})
            for key in inherited:
                self.assertIn(key, config['data'])
                self.assertNotIn(key, env)
            for key in expected.keys() - inherited:
                ref = env[key]['valueFrom']['configMapKeyRef']
                self.assertEqual(ref['name'], config['metadata']['name'])
                self.assertEqual(ref['key'], key)

    def test_nov_full_overlay_keeps_its_own_bindings(self):
        docs = self.render('overlays/spark-nov-full')
        driver = docs['Deployment/spark-decision']['spec']['template']['spec']['containers'][0]
        env = {entry['name']: entry for entry in driver['env']}
        for key in run_config()['data']:
            ref = env[key]['valueFrom']['configMapKeyRef']
            self.assertEqual(ref['name'], 'nov-full-20261212-run')
            self.assertFalse(ref.get('optional'))
        self.assertNotIn('valueFrom', env['KAFKA_BOOTSTRAP_SERVERS'])

    def test_airflow_worker_template_receives_release(self):
        docs = self.render('airflow')
        release = docs['ConfigMap/airflow-worker-release']['data']
        template = yaml.safe_load(docs['ConfigMap/airflow-executor']['data']['pod_template_file.yaml'])
        worker = template['spec']['containers'][0]
        self.assertEqual(worker['image'], release['image'])
        self.assertEqual(docs['ConfigMap/airflow-config']['data']['ML_TRAINING_GIT_COMMIT'], release['gitCommit'])
        training = docs['ConfigMap/airflow-training']['data']
        self.assertEqual(training['ML_REQUIRE_CUTOFF_MANIFESTS'], '1')
        self.assertEqual(training['ML_SHARED_QUALITY_CHECKER_ROOT'], '/opt/mlo/data-pipeline')
        self.assertEqual(next(v['value'] for v in worker['env'] if v['name'] == 'ML_TRAINING_GIT_COMMIT'),
                         release['gitCommit'])


if __name__ == '__main__':
    unittest.main()
