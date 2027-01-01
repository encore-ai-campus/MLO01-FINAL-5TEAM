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

    def daily_release(self):
        image = release.images.REPO + ':airflow-task-sha-1234567@sha256:' + 'a'*64
        env = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name='airflow-training', key=k)))
               for k in ('REPLAY_RUN_ID', 'REPLAY_FIRST_CUTOFF_UTC', 'REPLAY_INTERVAL_HOURS')]
        daily = dict(kind='Pod', spec=dict(containers=[dict(name='base', image=image, env=env)]))
        return {'image': image, 'daily-task.yaml': yaml.safe_dump(daily)}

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
        pod['containers'][0]['envFrom'] = [dict(configMapRef=dict(name=name))
                                           for name in ('airflow-config', 'airflow-training')]
        image = release.images.REPO + ':ml-train-sha-' + self.rev + '@sha256:' + 'd'*64
        worker = deepcopy(pod)
        worker['containers'][0].update(name='base', image=image,
                                       env=[dict(name='ML_TRAINING_GIT_COMMIT', value=self.rev)])
        worker['volumes'].append(dict(name='shared', persistentVolumeClaim=dict(claimName='airflow-shared')))
        pod['containers'][0]['volumeMounts'].append(dict(name='executor', mountPath='/opt/airflow/executor',
                                                         readOnly=True))
        templates = [dict(configMap=dict(name=name, items=[dict(key=k, path=k)]))
                     for name, k in [('airflow-executor', 'pod_template_file.yaml'),
                                     ('airflow-task-release', 'daily-task.yaml')]]
        pod['volumes'].append(dict(name='executor', projected=dict(sources=templates)))
        for key in ('airflow-config', 'airflow-worker-release', 'airflow-executor', 'airflow-managed-dags'):
            live['items'].append(dict(kind='ConfigMap', metadata=dict(name=key), data={'fixture': 'ok'}))
        live['items'][3]['data'] = {'pod_template_file.yaml': yaml.safe_dump(dict(kind='Pod', spec=worker))}
        live['items'][4]['data'] = code
        live['items'][2]['data'].update(image=image, gitCommit=self.rev)
        live['items'][1]['data'].update(ML_RETRAINING_OUTPUT_ROOT='/opt/airflow/shared/retraining',
                                        ML_TRAINING_GIT_COMMIT=self.rev)
        control = dict(AIRFLOW__CORE__EXECUTOR='KubernetesExecutor',
                       AIRFLOW__KUBERNETES_EXECUTOR__POD_TEMPLATE_FILE='/opt/airflow/executor/pod_template_file.yaml')
        live['items'].append(dict(kind='ConfigMap', metadata=dict(name='airflow-control-config'), data=control))
        pod['containers'][0]['envFrom'].insert(1, dict(configMapRef=dict(name='airflow-control-config')))
        rendered = deepcopy(live['items'])
        live['items'].append(dict(kind='ConfigMap', metadata=dict(name='airflow-task-release'), data=self.daily_release()))
        training = dict(REPLAY_RUN_ID='fixture-1', REPLAY_FIRST_CUTOFF_UTC='2019-10-01T00:00:00Z',
                        REPLAY_INTERVAL_HOURS='6', ML_REQUIRE_CUTOFF_MANIFESTS='1', MLFLOW_EXPERIMENT_ID='1')
        live['items'].append(dict(kind='ConfigMap', metadata=dict(name='airflow-training'), data=training))
        live['items'].append(dict(kind='ConfigMap', metadata=dict(name='airflow-dag'), data={}))
        for key in ('.airflowignore', 'training-worker-283.yaml',
                    'common_model_retraining_283_1218.py', 'replay_automation_283_1218.py'):
            live['items'][-1]['data'][key] = 'present'
        return live, pod, rendered

    def test_trial_control_preserves_only_reviewed_bindings(self):
        live, pod, rendered = self.airflow_fixture()
        target = rendered[0]['spec']['template']['spec']
        for spec in (pod, target):
            scheduler = next(c for c in spec['containers'] if c['name'] == 'scheduler')
            scheduler.setdefault('env', []).extend([
                dict(name=cutover.policy_checks.TRIAL_KEYS[0], value='True'),
                dict(name=cutover.policy_checks.TRIAL_KEYS[1], value='default,ml-trial-279')])
            scheduler['volumeMounts'].append(dict(name='trial-279-templates', readOnly=True,
                                                  mountPath='/opt/ml279/templates'))
            spec['volumes'].append(dict(name=cutover.TRIAL_TEMPLATES,
                                        configMap=cutover.trial_ref(cutover.TRIAL_TEMPLATES)))
            sources = cutover.dag_volume(spec)['projected']['sources']
            sources.append(dict(configMap=cutover.trial_ref(cutover.TRIAL_DAG)))
        for name, keys in cutover.TRIAL_FILES.items():
            live['items'].append(dict(kind='ConfigMap', metadata=dict(name=name), data=dict.fromkeys(keys, 'ok')))
        saved = deepcopy(live)
        self.assertEqual(cutover.compare('airflow', live, rendered), [])
        self.assertEqual(live, saved)
        scheduler['env'][-1]['value'] = 'default,other'
        self.assertIn('airflow.trial-279-namespaces', cutover.compare('airflow', live, rendered))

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
        issues = cutover.compare('airflow', live, rendered)
        self.assertIn('airflow.output-root', issues)
        self.assertIn('airflow.executor-content', issues)
        self.assertIn('scheduler.env.ML_RETRAINING_OUTPUT_ROOT', issues)

        live['items'][4]['data']['replay_automation.py'] = 'different'
        self.assertIn('airflow.dag-content.replay_automation.py', cutover.compare('airflow', live, rendered))
        pod['volumes'].append(dict(name='trial-279-templates'))
        self.assertIn('airflow.trial-279-templates', cutover.compare('airflow', live, rendered))

    def test_airflow_training_and_overrides(self):
        live, pod, rendered = self.airflow_fixture()
        training = live['items'][-2]['data']
        for key in ('REPLAY_RUN_ID', 'REPLAY_FIRST_CUTOFF_UTC', 'REPLAY_INTERVAL_HOURS'):
            value = training.pop(key)
            with self.subTest(key=key):
                self.assertIn('airflow.missing.' + key, cutover.compare('airflow', live, rendered))
            training[key] = value
        with patch.dict(training, REPLAY_INTERVAL_HOURS='5'):
            self.assertIn('airflow.invalid-training', cutover.compare('airflow', live, rendered))
        with patch.dict(training, ML_RETRAINING_OUTPUT_ROOT='/private-fixture'):
            errors = cutover.compare('airflow', live, rendered)
            self.assertIn('airflow.invalid-training', errors)
            self.assertNotIn('private-fixture', str(errors))
        for docs in (live['items'], rendered):
            with patch.dict(docs[1]['data'], REPLAY_RUN_ID=training['REPLAY_RUN_ID']):
                self.assertIn('airflow.runtime-override', cutover.compare('airflow', live, rendered))
        pod['containers'][0]['env'] = [dict(name='REPLAY_RUN_ID', value=training['REPLAY_RUN_ID'])]
        self.assertIn('airflow.runtime-override', cutover.compare('airflow', live, rendered))

    def test_materials_require_external_pair(self):
        live, pod, rendered = self.airflow_fixture()
        training = live['items'][-2]['data']
        training.update(REPLAY_FIRST_CUTOFF_UTC='2019-11-27T00:00:00Z',
                        ML_REPLAY_MATERIALS_PATH='/opt/airflow/shared/retraining/inputs.json')
        self.assertIn('airflow.invalid-training', cutover.compare('airflow', live, rendered))
        training['ML_REPLAY_MATERIALS_SHA256_PATH'] = training['ML_REPLAY_MATERIALS_PATH'] + '.sha256'
        self.assertEqual(cutover.compare('airflow', live, rendered), [])
        with patch.dict(rendered[1]['data'], ML_REPLAY_MATERIALS_SHA256='a'*64):
            self.assertIn('airflow.runtime-override', cutover.compare('airflow', live, rendered))
        pod['containers'][0]['env'] = [dict(name='ML_REPLAY_MATERIALS_PATH', value='override')]
        self.assertIn('airflow.runtime-override', cutover.compare('airflow', live, rendered))

    def test_replay_id_must_match_job_namespace_rules(self):
        live, _, rendered = self.airflow_fixture()
        training = live['items'][-2]['data']
        for run in ('base', 'current', '-x', 'x-', 'x'*64):
            with self.subTest(run=run), patch.dict(training, REPLAY_RUN_ID=run):
                self.assertIn('airflow.invalid-training', cutover.compare('airflow', live, rendered))
        for run in ('a', 'a-b', 'z'*63):
            with self.subTest(run=run), patch.dict(training, REPLAY_RUN_ID=run):
                self.assertEqual(cutover.compare('airflow', live, rendered), [])

    def test_executor_settings_cannot_be_shadowed_by_configmap_imports(self):
        live, _, rendered = self.airflow_fixture()
        training = live['items'][-2]['data']
        for field in ('AIRFLOW__CORE__EXECUTOR', 'AIRFLOW__KUBERNETES_EXECUTOR__POD_TEMPLATE_FILE'):
            with self.subTest(field=field), patch.dict(training, {field: 'private-fixture'}):
                issues = cutover.compare('airflow', live, rendered)
                self.assertIn('airflow.invalid-training', issues)
                self.assertNotIn('private-fixture', str(issues))
        for item in (live['items'][1], live['items'][5], live['items'][-2]):
            for suffix in ('', '_NAMESPACE_LIST'):
                field = 'AIRFLOW__KUBERNETES_EXECUTOR__MULTI_NAMESPACE_MODE' + suffix
                with self.subTest(name=item['metadata']['name'], key=field), patch.dict(item['data'], {field: 'x'}):
                    self.assertIn('airflow.trial-279-namespaces', cutover.compare('airflow', live, rendered))

    def test_cd_rejects_external_executor_keys_before_pod_probe(self):
        live, _, _ = self.airflow_fixture()
        policy = cutover.policy_checks
        for key in (*policy.EXECUTOR_KEYS, *policy.TRIAL_KEYS):
            with self.subTest(key=key):
                training = {**live['items'][-2]['data'], key: 'private-fixture'}
                cd = unittest.mock.Mock()
                config = {k: live['items'][1]['data'][k] for k in (policy.OUTPUT, policy.COMMIT)}
                cd.kube.side_effect = [json.dumps(data)[1:-1] for data in (config, training)]
                facts = policy.airflow_runtime(cd)
                self.assertIn('"' + key + '"', cd.kube.call_args.args[-1])
                self.assertEqual(cd.kube.call_count, 2)
                self.assertFalse(facts['runtime_ok'])
                self.assertNotIn('private-fixture', str(facts))

    def test_reconcile_only_allows_original_scheduler_dag_volume(self):
        live, pod, rendered = self.airflow_fixture()
        live['items'][-1]['data'].update(live['items'][4]['data'])
        args = unittest.mock.Mock(action='reconcile', app='airflow', check_refs=False)
        args.rendered.read_bytes.return_value = yaml.safe_dump_all(rendered).encode()
        original = dict(name='dags', configMap=dict(name='airflow-dag', defaultMode=420))
        pod['volumes'][0] = original
        args.live.read_bytes.return_value = json.dumps(live).encode()
        cutover.require_match(args, None)
        for source in (dict(name='other'), dict(name='airflow-dag', optional=True),
                       dict(name='airflow-dag', items=[])):
            with self.subTest(source=source), patch.dict(original, configMap=source):
                args.live.read_bytes.return_value = json.dumps(live).encode()
                with self.assertRaisesRegex(ValueError, 'airflow.invalid-scheduler-source'):
                    cutover.require_match(args, None)
        with patch.dict(pod['containers'][0]['volumeMounts'][0], subPath='one.py'):
            args.live.read_bytes.return_value = json.dumps(live).encode()
            with self.assertRaisesRegex(ValueError, 'airflow.invalid-scheduler-source'):
                cutover.require_match(args, None)

    def test_only_existing_dag_volume_may_change_during_reconcile(self):
        live, _, rendered = self.airflow_fixture()
        data = live['items'][3]['data']
        old = yaml.safe_load(data['pod_template_file.yaml'])
        old['spec']['volumes'][0] = dict(name='dags', configMap=dict(name='airflow-dag'))
        data['pod_template_file.yaml'] = yaml.safe_dump(old)
        self.assertEqual(cutover.compare('airflow', live, rendered), ['airflow.projection.airflow-executor'])
        base = old['spec']['containers'][0]
        claim = old['spec']['volumes'][1]['persistentVolumeClaim']
        for field, change in [(base, dict(image='old')), (base, dict(env=[])), (claim, dict(claimName='other'))]:
            with patch.dict(field, change):
                data['pod_template_file.yaml'] = yaml.safe_dump(old)
                self.assertIn('airflow.executor-content', cutover.compare('airflow', live, rendered))

    def test_training_worker_matches_release_and_sources(self):
        live, _, rendered = self.airflow_fixture()
        for change in (dict(image='unverified'), dict(env=[]), dict(envFrom=[])):
            data = deepcopy(rendered)
            worker = yaml.safe_load(data[3]['data']['pod_template_file.yaml'])
            worker['spec']['containers'][0].update(change)
            data[3]['data']['pod_template_file.yaml'] = yaml.safe_dump(worker)
            self.assertIn('airflow.invalid-worker', cutover.compare('airflow', live, data))
        rendered[1]['data']['ML_TRAINING_GIT_COMMIT'] = 'c'*40
        self.assertIn('airflow.worker-release', cutover.compare('airflow', live, rendered))

    def test_scheduler_template_and_registered_daily_task(self):
        live, pod, rendered = self.airflow_fixture()
        volume = pod['volumes'][1]['projected']['sources'][1]['configMap']
        with patch.dict(volume, items=[]):
            self.assertIn('airflow.executor-route', cutover.compare('airflow', live, rendered))
        daily = live['items'].pop(-3)
        self.assertIn('airflow.missing.airflow-task-release', cutover.compare('airflow', live, rendered))
        template = yaml.safe_load(daily['data']['daily-task.yaml'])
        template['spec']['containers'][0]['env'][1]['valueFrom']['configMapKeyRef']['optional'] = True
        daily['data']['daily-task.yaml'] = yaml.safe_dump(template)
        live['items'].append(daily)
        self.assertIn('airflow.invalid-daily-task', cutover.compare('airflow', live, rendered))

    def test_daily_application_rejects_replay_key_shadowing(self):
        data = self.daily_release()
        daily = yaml.safe_load(data['daily-task.yaml'])
        daily['spec']['containers'][0]['env'][0] = dict(name='REPLAY_RUN_ID', value='fixture-1')
        data['daily-task.yaml'] = yaml.safe_dump(daily)
        name = 'airflow-task-release'
        rendered = [dict(kind='ConfigMap', metadata=dict(name=name), data=data)]
        self.assertEqual(cutover.compare(name, dict(kind='List', items=rendered), rendered),
                         ['airflow.invalid-daily-task'])

    def test_reconcile_cannot_ignore_bad_runtime_or_worker(self):
        live, _, rendered = self.airflow_fixture()
        live['items'][-2]['data'].pop('REPLAY_RUN_ID')
        live['items'][3]['data'].clear()
        args = unittest.mock.Mock(action='reconcile', app='airflow', check_refs=False)
        args.live.read_bytes.return_value = json.dumps(live).encode()
        args.rendered.read_bytes.return_value = yaml.safe_dump_all(rendered).encode()
        with self.assertRaisesRegex(ValueError, 'executor-content.*missing.REPLAY_RUN_ID'):
            cutover.require_match(args, None)

    def test_trial_input_environment_references(self):
        for override in (dict(envFrom=[dict(configMapRef=dict(name='trial-279-input'))]),
                         dict(env=[dict(name='X', valueFrom=dict(configMapKeyRef=dict(name='trial-279-input')))])):
            self.assertIn('airflow.trial-279-input', cutover.trial_inputs(dict(containers=[override])))

    def test_inventory_coverage(self):
        self.assertEqual(set(self.targets), cutover.CHECKED_APPS | {'live-redis-consumer'})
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
            data = self.daily_release() if task else yaml.safe_load(subprocess.check_output(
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

    def test_live_redis_manual_registration_only(self):
        name = 'live-redis-consumer'
        target = self.targets[name]
        manual = cutover.operation('stage', target, {}, self.repo)
        self.assertEqual(manual, target)
        self.assertEqual(manual['spec']['source']['path'], 'apps/live-redis-consumer')
        self.assertEqual(manual['spec']['syncPolicy'], {'syncOptions': ['FailOnSharedResource=true']})
        with self.assertRaises(ValueError):
            cutover.operation('enable', target, {name: self.snapshot(manual)}, self.repo, self.rev)
        with self.assertRaises(ValueError):
            release.gitops_preview({'applications': {name: {'action': 'sync'}}})
        with self.assertRaises(ValueError):
            cutover.operation('stage', target, {name: self.snapshot(manual)}, self.repo)
        with self.assertRaises(ValueError):
            release.gitops_source(target, name)
        for change in ({'automated': {}}, {'syncOptions': []}):
            bad = deepcopy(target)
            bad['spec']['syncPolicy'].update(change)
            with self.assertRaises(ValueError):
                cutover.operation('stage', bad, {}, self.repo)

    def test_staged_then_enabled_one_application_at_a_time(self):
        self.assertEqual(len(self.targets), 16)
        for name, target in self.targets.items():
            if name == 'live-redis-consumer':
                continue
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
