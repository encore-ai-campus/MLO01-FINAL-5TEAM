"""Exercise the manual GitOps handover with synthetic snapshots only."""
import base64
import json
from unittest.mock import patch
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

    def comparison(self, app, container):
        pod = dict(containers=[dict(name=container, image='image@sha256:' + 'a'*64)])
        deployment = dict(kind='Deployment', metadata=dict(name=app), spec=dict(template=dict(spec=pod)))
        return dict(kind='List', items=[deployment]), pod

    def test_runtime_migration_preserves_effective_values(self):
        live, pod = self.comparison('frontend', 'django')
        data = dict(SCREEN_BEHAVIOR_SCOPE='live', REC_HOME_EXPLORATION_ENABLED='0')
        live['items'].append(dict(kind='ConfigMap', metadata=dict(name='old'), data=data))
        pod['containers'][0]['envFrom'] = [dict(configMapRef=dict(name='old'))]
        rendered = deepcopy(live['items'])
        rendered[1]['metadata']['name'] = 'new'
        container = rendered[0]['spec']['template']['spec']['containers'][0]
        container.pop('envFrom')
        container['env'] = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name='new', key=k))) for k in data]
        self.assertEqual(cutover.compare('frontend', live, rendered), [])
        data['SCREEN_BEHAVIOR_SCOPE'] = 'auto'
        pod['containers'][0]['env'] = [dict(name='REC_HOME_EXPLORATION_ENABLED', value='1')]
        self.assertEqual(cutover.compare('frontend', live, rendered),
                         ['django.env.REC_HOME_EXPLORATION_ENABLED', 'django.env.SCREEN_BEHAVIOR_SCOPE'])
        with self.assertRaises(KeyError):
            cutover.compare('frontend', live, rendered[:1])

    def test_web_reference_drift(self):
        live, pod = self.comparison('frontend', 'django')
        data = dict(SCREEN_BEHAVIOR_SCOPE='auto', REC_HOME_EXPLORATION_ENABLED='1')
        live['items'].append(dict(kind='ConfigMap', metadata=dict(name='old'), data=data))
        env = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name='old', key=k))) for k in data]
        pod['containers'][0]['env'] = env
        desired = deepcopy(live['items'])
        desired[1]['metadata']['name'] = 'new'
        for entry in desired[0]['spec']['template']['spec']['containers'][0]['env']:
            entry['valueFrom']['configMapKeyRef']['name'] = 'new'
        env[0] = dict(name='SCREEN_BEHAVIOR_SCOPE', value='auto')
        self.assertEqual(cutover.compare('frontend', live, desired), [])
        self.assertEqual(cutover.compare('frontend', live, desired, check_refs=True),
                         sorted('django.configMapKeyRef.' + k for k in data))
        aligned = deepcopy(desired)
        aligned[0]['spec']['template']['spec']['containers'][0]['env'][0]['valueFrom']['configMapKeyRef']['optional'] = False
        self.assertEqual(cutover.compare('frontend', dict(kind='List', items=aligned), desired, check_refs=True), [])

    def test_enable_blocks_duplicate_import(self):
        live, pod = self.comparison('backend', 'fastapi')
        data = dict(REC_HOME_EXPLORATION_ENABLED='1', REC_FALLBACK_LIVE_RUN_ID='private-fixture')
        live['items'].append(dict(kind='ConfigMap', metadata=dict(name='runtime'), data=data))
        item = pod['containers'][0]
        item['env'] = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name='runtime', key=k))) for k in data]
        item['envFrom'] = [dict(secretRef=dict(name='fixture'))]
        desired = deepcopy(live['items'])
        item['envFrom'].append(dict(configMapRef=dict(name='runtime')))
        self.assertEqual(cutover.compare('backend', live, desired), [])
        with tempfile.TemporaryDirectory() as tmp:
            before, after = Path(tmp)/'live', Path(tmp)/'rendered'
            before.write_text(json.dumps(live))
            after.write_text(yaml.safe_dump_all(desired))
            args = ['tool', 'enable', '--app', 'backend', '--live', str(before), '--rendered', str(after)]
            with patch('sys.argv', args), self.assertRaisesRegex(ValueError, 'fastapi.configMapRef') as err:
                cutover.main()
            self.assertNotIn('private-fixture', str(err.exception))

    def test_web_modes_and_cutover_drift(self):
        for app, key in [('frontend', 'django'), ('backend', 'fastapi')]:
            live, pod = self.comparison(app, key)
            data = {'REC_HOME_EXPLORATION_ENABLED': '1'}
            if app == 'frontend':
                data['SCREEN_BEHAVIOR_SCOPE'] = 'auto'
            else:
                data['REC_FALLBACK_LIVE_RUN_ID'] = 'fixture'
            live['items'].append(dict(kind='ConfigMap', metadata=dict(name='runtime'), data=data))
            pod['containers'][0]['envFrom'] = [dict(configMapRef=dict(name='runtime'))]
            rendered = deepcopy(live['items'])
            self.assertEqual(cutover.compare(app, live, rendered), [])
            data['REC_HOME_EXPLORATION_ENABLED'] = '0'
            self.assertEqual(cutover.compare(app, live, rendered), [key + '.env.REC_HOME_EXPLORATION_ENABLED'])
            for flag in ('invalid', None):
                if flag is None:
                    del data['REC_HOME_EXPLORATION_ENABLED']
                else:
                    data['REC_HOME_EXPLORATION_ENABLED'] = flag
                self.assertEqual(cutover.compare(app, live, deepcopy(live['items'])), [key + '.exploration-mode'])

    def test_frontend_scope_combinations(self):
        live, pod = self.comparison('frontend', 'django')
        for flag, scope, valid in [('1', 'auto', True), ('0', 'live', True), ('0', 'auto', True),
                                   ('1', 'live', False), ('0', 'invalid', False), ('1', None, False)]:
            with self.subTest(flag=flag, scope=scope):
                env = [dict(name='REC_HOME_EXPLORATION_ENABLED', value=flag)]
                if scope is not None:
                    env.append(dict(name='SCREEN_BEHAVIOR_SCOPE', value=scope))
                pod['containers'][0]['env'] = env
                self.assertEqual(cutover.compare('frontend', live, deepcopy(live['items'])),
                                 [] if valid else ['django.screen-mode'])

    def test_backend_override_and_secret_redaction(self):
        live, pod = self.comparison('backend', 'fastapi')
        item = pod['containers'][0]
        item['env'] = [dict(name='REC_HOME_EXPLORATION_ENABLED', value='0'),
                       dict(name='REC_FALLBACK_LIVE_RUN_ID', value='private-fixture')]
        rendered = deepcopy(live['items'])
        item['env'][1]['value'] = 'other-fixture'
        self.assertEqual(cutover.compare('backend', live, rendered), ['fastapi.env.REC_FALLBACK_LIVE_RUN_ID'])
        with self.assertRaises(ValueError):
            cutover.compare('backend', live, rendered + [dict(kind='Secret')])
        with self.assertRaises(ValueError):
            cutover.compare('backend', live, rendered * 2)

    def test_feedback_preserves_storage_and_image(self):
        live, pod = self.comparison('feedback-bronze-1216', 'feedback')
        pod['volumes'] = [dict(name='state', persistentVolumeClaim=dict(claimName='state'))]
        rendered = deepcopy(live['items'])
        pod['volumes'].clear()
        pod['containers'][0].update(image='other', args=['changed'])
        self.assertEqual(cutover.compare('feedback-bronze-1216', live, rendered),
                         ['feedback.args', 'feedback.image', 'persistent-volume'])

    def airflow_fixture(self):
        live, pod = self.comparison('airflow', 'scheduler')
        external = ['.airflowignore', 'training-worker-283.yaml', 'common_model_retraining_283_1218.py',
                    'replay_automation_283_1218.py']
        folder = release.K8S / 'airflow/dags'
        code = {p.name: p.read_text(encoding='utf8') for p in folder.glob('*.py')}
        sources = []
        for name, files in [('airflow-dag', external), ('airflow-managed-dags', code)]:
            sources.append(dict(configMap=dict(name=name, items=[dict(key=k, path=k) for k in files])))
        pod['volumes'] = [dict(name='dags', projected=dict(sources=sources))]
        pod['containers'][0]['volumeMounts'] = [dict(name='dags', mountPath='/opt/team-dags')]
        pod['containers'][0]['envFrom'] = [dict(configMapRef=dict(name='airflow-config'))]
        for key in ('airflow-config', 'airflow-worker-release', 'airflow-executor', 'airflow-managed-dags'):
            live['items'].append(dict(kind='ConfigMap', metadata=dict(name=key), data={'fixture': 'ok'}))
        live['items'][3]['data'] = {'pod_template_file.yaml': yaml.safe_dump(dict(spec=pod))}
        live['items'][4]['data'] = code
        live['items'][2]['data'].update(image='fixture', gitCommit=self.rev)
        live['items'][1]['data']['ML_RETRAINING_OUTPUT_ROOT'] = '/opt/airflow/shared/retraining'
        rendered = deepcopy(live['items'])
        for key in ('airflow-training', 'airflow-dag'):
            live['items'].append(dict(kind='ConfigMap', metadata=dict(name=key), data={}))
        for key in ('.airflowignore', 'training-worker-283.yaml',
                    'common_model_retraining_283_1218.py', 'replay_automation_283_1218.py'):
            live['items'][-1]['data'][key] = 'present'
        return live, pod, rendered

    def test_trial_references_block_handover(self):
        for trial in ('trial-279-dag-source', 'trial-279-templates'):
            live, pod, rendered = self.airflow_fixture()
            sources = pod['volumes'][0]['projected']['sources']
            sources.append(dict(configMap=dict(name=trial)))
            self.assertIn('airflow.' + trial, cutover.compare('airflow', live, rendered))
        live, pod, rendered = self.airflow_fixture()
        pod['volumes'].append(dict(name='other', configMap=dict(name='trial-279-templates')))
        self.assertIn('airflow.trial-279-templates', cutover.compare('airflow', live, rendered))

    def test_airflow_missing_mount_or_external_file(self):
        live, _, rendered = self.airflow_fixture()
        rendered[0]['spec']['template']['spec']['containers'][0]['volumeMounts'].clear()
        self.assertIn('airflow.invalid-scheduler-target', cutover.compare('airflow', live, rendered))
        live, _, rendered = self.airflow_fixture()
        del live['items'][-1]['data']['training-worker-283.yaml']
        self.assertIn('airflow.missing.training-worker-283.yaml', cutover.compare('airflow', live, rendered))

    def test_airflow_projection_paths(self):
        for where in ('scheduler', 'executor'):
            live, _, rendered = self.airflow_fixture()
            data = rendered[3]['data']
            template = yaml.safe_load(data['pod_template_file.yaml'])
            obj = template if where == 'executor' else rendered[0]['spec']['template']
            items = obj['spec']['volumes'][0]['projected']['sources'][0]['configMap']['items']
            items[0]['path'] = 'renamed'
            data['pod_template_file.yaml'] = yaml.safe_dump(template)
            self.assertIn('airflow.invalid-' + where + '-target', cutover.compare('airflow', live, rendered))

    def test_airflow_source_and_external_ownership(self):
        live, _, rendered = self.airflow_fixture()
        for docs in (live['items'], rendered):
            docs[4]['data']['replay_automation.py'] = 'old code'
        self.assertIn('airflow.source-drift', cutover.compare('airflow', live, rendered))
        rendered.append(dict(kind='ConfigMap', metadata=dict(name='trial-279-dag-source')))
        with self.assertRaisesRegex(ValueError, 'unmanaged'):
            cutover.compare('airflow', live, rendered)

    def test_airflow_projections_and_output(self):
        live, pod, rendered = self.airflow_fixture()
        self.assertEqual(cutover.compare('airflow', live, rendered), [])
        live['items'][1]['data']['ML_RETRAINING_OUTPUT_ROOT'] += '/test'
        live['items'][3]['data'].clear()
        self.assertEqual(cutover.compare('airflow', live, rendered),
                         ['airflow.projection.airflow-executor', 'scheduler.env.ML_RETRAINING_OUTPUT_ROOT'])

        live['items'][4]['data']['replay_automation.py'] = 'different'
        self.assertIn('airflow.dag-content.replay_automation.py', cutover.compare('airflow', live, rendered))
        pod['volumes'].append(dict(name='trial-279-templates'))
        self.assertIn('airflow.trial-279-templates', cutover.compare('airflow', live, rendered))

    def test_inventory_coverage(self):
        self.assertEqual(set(self.targets), cutover.CHECKED_APPS)
        for name in cutover.WORKER_APPS | set(release.TEMPLATES):
            with self.subTest(name=name), patch('sys.argv', ['tool', 'enable', '--app', name]), \
                    patch('sys.stderr'), patch.object(cutover, 'operation') as operation, self.assertRaises(SystemExit):
                cutover.main()
            operation.assert_not_called()

    def runtime_fixture(self, name):
        live, pod = self.comparison(name, name)
        dep = live['items'][0]
        dep['metadata']['uid'] = 'dep'
        desired = deepcopy(dep)
        image = pod['containers'][0].pop('image')
        pod['containers'][0]['image'] = 'local:v1'
        ref = dict(controller=True, kind='Deployment', uid='dep')
        live['items'].append(dict(kind='ReplicaSet', metadata=dict(uid='rs', ownerReferences=[ref])))
        owner = dict(controller=True, kind='ReplicaSet', uid='rs')
        status = dict(phase='Running', conditions=[dict(type='Ready', status='True')],
                      containerStatuses=[dict(name=name, ready=True, imageID='docker.io/' + image)])
        live['items'].append(dict(kind='Pod', metadata=dict(name='active', uid='pod', ownerReferences=[owner]),
                                  status=status))
        return live, [desired]

    def test_digest_and_pin_are_independent(self):
        for name in ('cart-worker', 'mlflow'):
            live, desired = self.runtime_fixture(name)
            old = deepcopy(live['items'][-1])
            old['metadata'].update(deletionTimestamp='now', uid='old')
            old['status']['containerStatuses'][0]['imageID'] = 'unknown'
            live['items'].append(old)
            result = cutover.runtime_images(name, live, desired)
            self.assertEqual(result, dict(runtime_match=True, declaration_match=False, active=1, terminating=1))
            self.assertIn(name + '.' + name + '.image', cutover.compare(name, live, desired))
            live['items'].pop(-2)
            with self.assertRaises(ValueError):
                cutover.runtime_images(name, live, desired)

    def test_evictions_count_as_neither_active_nor_terminating(self):
        for name in ('cart-worker', 'mlflow'):
            live, desired = self.runtime_fixture(name)
            old = dict(kind='Pod', metadata=dict(uid='evicted'), status=dict(phase='Failed', reason='Evicted'))
            live['items'].extend([old, dict(kind='Pod', metadata=dict(uid='ending', deletionTimestamp='now'))])
            result = cutover.runtime_images(name, live, desired)
            self.assertEqual(result, dict(runtime_match=True, declaration_match=False, active=1, terminating=1))
            old['status']['reason'] = 'Error'
            with self.assertRaisesRegex(ValueError, 'ambiguous active Pod set'):
                cutover.runtime_images(name, live, desired)

    def test_runtime_image_evidence(self):
        for case in ('not-ready', 'foreign', 'incomplete', 'missing-id'):
            live, desired = self.runtime_fixture('mlflow')
            pod = live['items'][-1]
            if case == 'not-ready':
                pod['status']['conditions'][0]['status'] = 'False'
            elif case == 'foreign':
                pod['metadata']['ownerReferences'][0]['uid'] = 'different'
            elif case == 'incomplete':
                live['metadata'] = {'continue': 'next'}
            else:
                pod['status']['containerStatuses'][0]['imageID'] = ''
            with self.subTest(case=case), self.assertRaises(ValueError):
                cutover.runtime_images('mlflow', live, desired)

    def test_runtime_image_mismatch(self):
        live, desired = self.runtime_fixture('cart-worker')
        live['items'][0]['spec'] = deepcopy(desired[0]['spec'])
        live['items'][-1]['status']['containerStatuses'][0]['imageID'] = 'sha256:' + 'b'*64
        result = cutover.runtime_images('cart-worker', live, desired)
        self.assertFalse(result['runtime_match'])
        self.assertTrue(result['declaration_match'])

    def test_worker_inventory(self):
        docs = []
        for dep, names in release.WORKLOADS['redis-consumer']:
            live, pod = self.comparison(dep, names[0])
            item = live['items'][0]
            item['metadata']['generation'] = 1
            item['status'] = dict(observedGeneration=1, readyReplicas=1, availableReplicas=1, updatedReplicas=1)
            docs.append(item)
        live = dict(kind='List', items=deepcopy(docs))
        self.assertEqual(cutover.compare('redis-consumer', live, docs), [])
        live['items'][0]['spec']['template']['spec']['containers'][0]['resources'] = {}
        self.assertEqual(cutover.compare('redis-consumer', live, docs), [])
        live['items'].pop()
        live['items'][0]['status']['readyReplicas'] = 0
        live['items'][0]['spec']['template']['spec']['containers'][0]['args'] = ['private-fixture']
        issues = cutover.compare('redis-consumer', live, docs)
        self.assertIn('redis-recovery-watcher.missing-deployment', issues)
        self.assertIn('redis-consumer.not-ready', issues)
        self.assertIn('redis-consumer.redis-consumer.args', issues)
        self.assertNotIn('private-fixture', str(issues))

    def test_stopped_streams(self):
        for name in ('spark-nov-full', 'delta'):
            dep, names = release.WORKLOADS[name][0]
            live, pod = self.comparison(dep, names[0])
            desired = deepcopy(live['items'])
            live['items'][0]['spec']['replicas'] = 0
            self.assertIn(dep + '.replicas', cutover.compare(name, live, desired))

    def test_template_inventory(self):
        for name, cm in release.TEMPLATES.items():
            task = name == 'airflow-task-release'
            field = 'daily-task.yaml' if task else 'job.yaml'
            image = 'local@sha256:' + 'a'*64
            pod = dict(containers=[dict(image=image)])
            doc = dict(kind='Pod', spec=pod) if task else dict(kind='Job', spec=dict(template=dict(spec=pod)))
            data = {'image': image, field: yaml.safe_dump(doc)} if task else yaml.safe_load(subprocess.check_output(
                ['kubectl', 'kustomize', str(release.K8S / name)]))['data']
            desired = [dict(kind='ConfigMap', metadata=dict(name=cm), data=data)]
            live = dict(kind='List', items=[])
            self.assertEqual(cutover.compare(name, live, desired), [name + '.missing-template'])
            live['items'] = deepcopy(desired)
            self.assertEqual(cutover.compare(name, live, desired), [])
            live['items'][0]['data'][field] += '# changed'
            self.assertEqual(cutover.compare(name, live, desired), [name + '.template-content'])
            data['image'] = 'mutable'
            self.assertEqual(cutover.compare(name, live, desired), [name + '.template-image'])

    def test_identical_invalid_job_templates_cannot_pass(self):
        for app in ('replay', 'day-close'):
            doc = yaml.safe_load(subprocess.check_output(['kubectl', 'kustomize', str(release.K8S / app)]))
            data = doc['data']
            job = yaml.safe_load(data['job.yaml'])
            pod = job['spec']['template']['spec']
            if app == 'replay':
                pod['containers'][0]['env'][0]['valueFrom']['configMapKeyRef']['optional'] = True
            else:
                pod['containers'][0].pop('envFrom')
            data['job.yaml'] = yaml.safe_dump(job)
            self.assertEqual(cutover.compare(app, dict(kind='List', items=[doc]), [doc]),
                             [app + '.template-inputs'])

    def test_replay_comparison_needs_matching_run_evidence(self):
        rendered = subprocess.check_output(['kubectl', 'kustomize', str(release.K8S / 'replay')])
        run = dict(RUN_ID='offline-1', ACTION_TOPIC='actions', REFINED_TOPIC='refined', DATA06_REPLAY_SPEED='1')
        live, pod = self.comparison('redis-consumer', 'redis-consumer')
        env = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name='nov-full-20261212-run', key=k))) for k in run]
        pod['containers'][0]['env'] = [dict(name='KAFKA_BOOTSTRAP_SERVERS', value='a:9092'), *env]
        maps = {'redis-consumer-run': run, 'nov-full-20261212-run': run,
                'airflow-training': {'REPLAY_RUN_ID': 'offline-1'},
                'pipeline-config': {'KAFKA_BOOTSTRAP_SERVERS': 'a:9092'}}
        live['items'].append(yaml.safe_load(rendered))
        live['items'].extend(dict(kind='ConfigMap', metadata=dict(name=k), data=v) for k, v in maps.items())
        proof = dict(delta_state_phase='Bound', replay_run_id='offline-1',
                     workload_path='releases/offline-1/workload.parquet',
                     secret_keys={'team5-dockerhub': ['.dockerconfigjson']})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = cutover.argparse.Namespace(app='replay', action='compare', run_id='offline-1',
                                              rendered=root/'template', live=root/'live',
                                              check_refs=False, job_evidence=None)
            args.rendered.write_bytes(rendered)
            args.live.write_text(json.dumps(live))
            with self.assertRaisesRegex(ValueError, 'job-evidence'):
                cutover.require_match(args, None)
            args.job_evidence = root/'evidence'
            args.job_evidence.write_text(json.dumps(proof))
            cutover.require_match(args, None)
            maps['airflow-training'].clear()
            args.live.write_text(json.dumps(live))
            with self.assertRaisesRegex(ValueError, 'settings differ'):
                cutover.require_match(args, None)

    def test_cli_cannot_skip_comparison(self):
        for action in ('reconcile', 'enable'):
            with patch('sys.argv', ['tool', action, '--app', 'frontend']), patch('sys.stderr'), \
                    patch.object(cutover, 'operation') as operation, self.assertRaises(SystemExit) as err:
                cutover.main()
            self.assertEqual(err.exception.code, 2)
            operation.assert_not_called()
        live, pod = self.comparison('cloudflared', 'cloudflared')
        with tempfile.TemporaryDirectory() as tmp:
            files = [Path(tmp) / filename for filename in ('live', 'rendered')]
            files[0].write_text(json.dumps(live))
            pod['containers'][0]['image'] = 'mutable'
            files[1].write_text(yaml.safe_dump(live['items'][0]))
            args = ['tool', 'enable', '--app', 'cloudflared', '--live', str(files[0]), '--rendered', str(files[1])]
            with patch('sys.argv', args), self.assertRaisesRegex(ValueError, 'cloudflared.image'):
                cutover.main()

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

    def test_reviewed_legacy_apps_only_transition_to_manual_comparison(self):
        for name in ('backend', 'frontend', 'feedback-bronze-1216', 'airflow'):
            target = self.targets[name]
            live = self.snapshot(yaml.safe_load(release.application_file(name).read_bytes()))
            spec = live['spec']
            overrides = spec['source']['kustomize'] = {}
            if name in ('frontend', 'backend'):
                overrides['images'] = ['old-image']
            if name != 'frontend':
                overrides['patches'] = [{'patch': 'sensitive-fixture'}]
            if name in ('airflow', 'frontend'):
                live['status']['sync']['status'] = 'OutOfSync'

            def plan(action, digest=None, revision=self.rev):
                return cutover.operation(action, target, {name: live}, self.repo, revision, digest)

            if name == 'backend':
                spec['syncPolicy'] = {'automated': {'enabled': True, 'prune': True}}
                with self.assertRaises(ValueError):
                    plan('review')
                self.assertEqual(plan('pause')[2:], [{'op': 'remove', 'path': '/spec/syncPolicy/automated'}])
                del spec['syncPolicy']['automated']
            with self.assertRaises(ValueError):
                plan('stage')
            review = plan('review')
            self.assertNotIn('sensitive-fixture', str(review))
            digest = review['review_sha256']
            for token, revision in [(None, self.rev), (digest, 'c'*40)]:
                with self.assertRaises(ValueError):
                    plan('reconcile', token, revision)
            live['status']['resources'] = [{'status': 'OutOfSync'}]
            with self.assertRaises(ValueError):
                plan('reconcile', digest)
            del live['status']['resources']
            patch = plan('reconcile', digest)
            self.assertEqual(len(patch), 3)
            self.assertEqual(patch[2]['path'], '/spec')
            live['spec'] = manual = patch[2]['value']
            self.assertNotIn('automated', manual['syncPolicy'])
            self.assertNotIn('kustomize', manual['source'])
            self.assertNotIn('ignoreDifferences', manual)
            self.assertEqual(manual['source']['targetRevision'], self.rev)
            with self.assertRaises(ValueError):
                plan('stage')
            live['status']['sync'].update(status='Synced', comparedTo={'source': deepcopy(manual['source'])})
            with self.assertRaises(ValueError):
                plan('enable')
            self.assertEqual(plan('stage')[2:], [{'op': 'replace', 'path': '/spec/source/targetRevision',
                                                 'value': 'main'}])
            manual['source']['targetRevision'] = 'main'
            with self.assertRaises(ValueError):
                plan('enable')
            live['status']['sync']['comparedTo']['source'] = deepcopy(manual['source'])
            self.assertEqual(plan('enable')[2]['value'], {'prune': False, 'selfHeal': False})

    def test_unknown_or_active_application_cannot_be_reconciled(self):
        target = self.targets['frontend']
        for field, value in [('operation', {'sync': {}}), ('spec.project', 'other'),
                             ('spec.source.targetRevision', 'feature'), ('spec.source.kustomize', {'other': []}),
                             ('spec.ignoreDifferences', [{}]), ('metadata.ownerReferences', [{}]),
                             ('status.health', {'status': 'Degraded'})]:
            app = self.snapshot(yaml.safe_load(release.application_file('frontend').read_bytes()))
            app['spec']['source']['kustomize'] = {'images': ['old']}
            node = app
            for key in field.split('.')[:-1]:
                node = node[key]
            node[field.split('.')[-1]] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                cutover.operation('review', target, {'frontend': app}, self.repo, self.rev)

    def test_duplicate_incomplete_or_conflicting_ownership(self):
        app = self.targets['frontend']
        for rows, meta in [([app, app], {}), ([], {'continue': 'next'})]:
            with self.assertRaises(ValueError):
                cutover.inventory(dict(kind='List', metadata=meta, items=rows))
        with self.assertRaisesRegex(ValueError, 'spark-ownership'):
            cutover.operation('stage', self.targets['spark-nov-full'], {'spark-decision': {}}, self.repo)
