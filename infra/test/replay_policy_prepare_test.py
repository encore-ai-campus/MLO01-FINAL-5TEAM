"""Offline tests for both replay preparation paths."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from infra.srcs.kubernetes.replay import start
from infra.srcs.support.rustfs.fallback_read_policy import SID, ROOT


def backlog(run, passed=True):
    return json.dumps(dict(run_id=run, check='simultaneous-batch-backlog', speed=15, passed=passed))


class ReplayPolicyPreparation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.policy = root / 'existing.json'
        self.original = {'Version': '2012-10-17', 'Statement': [
            {'Sid': 'Existing', 'Effect': 'Allow', 'Action': ['s3:GetObject'],
             'Resource': [ROOT + 'nov-full-20261212/*']}]}
        self.policy.write_text(json.dumps(self.original))
        self.output = root / 'review.json'
        self.job = root / 'job.yaml'
        self.job.write_text("""apiVersion: batch/v1
kind: Job
metadata: {name: event-replay-sample}
spec:
  template:
    spec:
      initContainers: [{name: verify-full-input}]
      containers:
        - name: producer
          envFrom: [{configMapRef: {name: sample-run}}]
""")
        mock = patch('subprocess.Popen', side_effect=AssertionError('External command'))
        mock.start()
        self.addCleanup(mock.stop)

    def render(self, *args):
        start.launch(start.parse_args(['sample', '--policy', str(self.policy),
                                       '--output', str(self.output), *args]))
        data = json.loads(self.output.read_bytes())
        self.assertEqual(json.loads(self.policy.read_bytes()), self.original)
        self.assertEqual(data['Statement'][0], self.original['Statement'][0])
        grant = data['Statement'][1]
        self.assertEqual(grant['Sid'], SID)
        self.assertEqual(grant['Action'], ['s3:GetObject'])
        self.assertTrue(all(k.startswith(ROOT + 'sample/') and '*' not in k for k in grant['Resource']))
        return grant['Resource']

    def test_standalone(self):
        version = 'pop-20191102T000000Z-r1'
        keys = self.render('--version', version, '--version', version)
        self.assertEqual(len(keys), 3)
        self.assertIn(ROOT + 'sample/manifest.json', keys)

    def test_long(self):
        keys = self.render('--long-job', str(self.job), '--start-date', '2019-11-01',
                           '--end-date', '2019-11-30')
        self.assertEqual(len(set(keys)), 60)
        self.assertIn(ROOT + 'sample/pop-20191102T000000Z-r1/popular.json', keys)
        self.assertIn(ROOT + 'sample/pop-20191201T000000Z-r1/popular.json.sha256', keys)
        self.assertNotIn(ROOT + 'sample/manifest.json', keys)

    def test_reject_other_run(self):
        self.job.write_text(self.job.read_text().replace('sample-run', 'other-run'))
        with self.assertRaises(ValueError):
            self.render('--long-job', str(self.job), '--version', 'pop-20191102T000000Z-r1')
        self.assertFalse(self.output.exists())

    def test_existing_file_preserved(self):
        self.output.write_text('keep')
        with self.assertRaises(FileExistsError):
            self.render('--version', 'pop-20191102T000000Z-r1')
        self.assertEqual(self.output.read_text(), 'keep')

    def test_missing_grant_never_starts(self):
        with self.assertRaisesRegex(ValueError, 'missing grants'):
            start.launch(start.parse_args(['sample', '--policy', str(self.policy),
                                           '--version', 'pop-20191102T000000Z-r1', '--start']))

    def test_missing_end_date(self):
        with self.assertRaises(ValueError):
            self.render('--start-date', '2019-11-01')
        self.assertFalse(self.output.exists())

    def make_job(self, command, args):
        data = yaml.safe_load(self.job.read_bytes())
        producer = data['spec']['template']['spec']['containers'][0]
        producer.update(command=command, args=args)
        self.job.write_text(yaml.safe_dump(data))

    def test_split_start_matches_short_window(self):
        for command, args in [(['python3', '-m', 'reco.replay_parquet'], ['events.parquet', '--remote-control']),
                              (['bash', '/opt/data06/scripts/start_replay.sh'], ['rehearsal'])]:
            self.make_job(command, args)
            job = start.long_job(self.job, 'sample')
            start.configure_retraining(job, '10')
            start.split_producer(job)
            container = job['spec']['template']['spec']['containers'][0]
            if 'python3' in command:
                self.assertEqual(container['args'][-2:], ['--start', '2019-11-26T23:50:00Z'])
            else:
                self.assertNotIn('--start', container['args'])
            container['env'].append(dict(name='DATA06_REPLAY_START_UTC', value='other'))
            with self.assertRaises(ValueError):
                start.split_producer(job)

    def test_split_plan_offline(self):
        self.make_job(['python3', '-m', 'reco.replay_parquet'], ['events.parquet', '--remote-control'])
        args = ['--long-job', str(self.job), '--start-date', '2019-11-26', '--split-training']
        with self.assertRaises(ValueError):
            self.render(*args)
        self.render(*args, '--new-run')
        def load(suffix):
            return json.loads(Path(str(self.output) + suffix).read_bytes())
        self.assertEqual(load('.plan.json'), dict(replay_run_id='sample', start='2019-11-26T23:50:00Z', auto_plan=True))
        self.assertEqual(load('.run-settings.json')['TEAM5_SPLIT_TRAINING'], '1')
        self.assertTrue(load('.airflow-settings.json')['ML_REPLAY_MATERIALS_PATH'].endswith('/_ml/sample/HH/materials.json'))
        daily, models = load('.airflow-policy.json')['Statement']
        self.assertEqual(daily['Resource'], ['arn:aws:s3:::team5-shop-test/day-close/sample/*'])
        self.assertEqual(len(models['Resource']), 56)
        self.assertNotIn('trials/', self.output.read_text())

    def test_preserve_existing_airflow_review(self):
        self.make_job(['bash', '/opt/data06/scripts/start_rehearsal.sh'], [])
        target = Path(str(self.output) + '.airflow-policy.json')
        target.write_text('keep')
        with self.assertRaises(FileExistsError):
            self.render('--new-run', '--long-job', str(self.job), '--start-date', '2019-11-26')
        self.assertEqual(target.read_text(), 'keep')
        self.assertFalse(self.output.exists())
        self.assertFalse(Path(str(self.output) + '.run-settings.json').exists())

    def test_retraining_direct_producer_ends_seven_hours_after_boundary(self):
        self.make_job(['python3', '-u', '-m', 'reco.replay_parquet'],
                      ['events.parquet', '--remote-control', '--replay-run-id', '$(RUN_ID)'])
        original = self.job.read_bytes()
        for speed, end in [('10', '2019-12-03T22:00:00Z'), ('15', '2019-12-05T09:00:00Z')]:
            job = start.long_job(self.job, 'sample')
            start.configure_retraining(job, speed)
            producer = job['spec']['template']['spec']['containers'][0]
            self.assertEqual(producer['args'][-2:], ['--end', end])
            self.assertIn({'name': 'DATA06_REPLAY_SPEED', 'value': speed}, producer['env'])
        self.assertEqual(self.job.read_bytes(), original)
        self.assertNotIn('--end', start.long_job(self.job, 'sample')['spec']['template']['spec']['containers'][0]['args'])

    def test_rehearsal_script_receives_pinned_end_and_speed(self):
        self.make_job(['bash', '/opt/data06/scripts/start_replay.sh'], ['rehearsal'])
        for speed, end in [('10', '2019-12-03T22:00:00Z'), ('15', '2019-12-05T09:00:00Z')]:
            job = start.long_job(self.job, 'sample')
            start.configure_retraining(job, speed)
            env = job['spec']['template']['spec']['containers'][0]['env']
            self.assertIn({'name': 'DATA06_REPLAY_END_UTC', 'value': end}, env)
            self.assertIn({'name': 'DATA06_REPLAY_SPEED', 'value': speed}, env)

    def test_new_review_selects_speed_and_daily_coverage_offline(self):
        self.make_job(['bash', '/opt/data06/scripts/start_rehearsal.sh'], [])
        options = ['--new-run', '--long-job', str(self.job), '--start-date', '2019-11-27']
        report = self.policy.with_name('backlog.json')
        for flag, speed, day in [(None, '10', '03'), (False, '10', '03'), (True, '15', '04')]:
            self.output = self.policy.with_name(f'review-{flag}.json')
            report.write_text(backlog('sample', flag))
            extra = [] if flag is None else ['--backlog-report', str(report)]
            keys = self.render(*options, *extra)
            self.assertIn(ROOT + f'sample/pop-201912{day}T000000Z-r1/popular.json', keys)
            settings = json.loads(Path(str(self.output) + '.run-settings.json').read_bytes())
            self.assertEqual(start.replay_speed('sample', settings.get(start.BACKLOG)), speed)
            self.assertEqual(settings['DATA06_REPLAY_SPEED'], speed)
            self.assertEqual(settings['RUN_ID'], 'sample')
            self.assertTrue(Path(str(self.output) + '.redis-patch.json').exists())

    def test_manual_boost_and_wrong_evidence_refused(self):
        self.make_job(['bash', '/opt/data06/scripts/start_rehearsal.sh'], [])
        options = ['--new-run', '--long-job', str(self.job), '--start-date', '2019-11-27']
        with self.assertRaisesRegex(ValueError, 'speed'):
            self.render(*options, '--retraining-speed', '15')
        for invalid in [backlog('other'), backlog('sample', 'true'), backlog('sample', 1),
                        backlog('sample').replace('15', '10'), '{"passed":true,"passed":false}', '{}']:
            with self.assertRaises(ValueError):
                start.replay_speed('sample', invalid)
        self.assertFalse(self.output.exists())

    def test_report_not_allowed_on_existing_replay(self):
        with self.assertRaisesRegex(ValueError, 'new-run'):
            self.render('--backlog-report', str(self.policy), '--version', 'v1')

    def test_retraining_review_requires_all_daily_grants_and_explicit_long_job(self):
        self.make_job(['bash', '/opt/data06/scripts/start_rehearsal.sh'], [])
        options = ['--retraining-speed', '15', '--start-date', '2019-11-01']
        with self.assertRaises(ValueError):
            self.render(*options, '--end-date', '2019-12-04')
        options.extend(['--long-job', str(self.job)])
        with self.assertRaises(ValueError):
            self.render(*options, '--end-date', '2019-11-30')
        with self.assertRaises(ValueError):
            self.render('--long-job', str(self.job), '--retraining-speed', '15',
                        '--start-date', '2019-12-01', '--end-date', '2019-12-04')
        keys = self.render(*options, '--end-date', '2019-12-04')
        self.assertIn(ROOT + 'sample/pop-20191204T000000Z-r1/popular.json', keys)

    def test_retraining_review_and_mock_submission_use_same_end(self):
        self.make_job(['bash', '/opt/data06/scripts/start_rehearsal.sh'], [])
        options = ['sample', '--long-job', str(self.job), '--retraining-speed', '10',
                   '--start-date', '2019-11-27', '--end-date', '2019-12-02']
        start.launch(start.parse_args([*options, '--policy', str(self.policy), '--output', str(self.output)]))
        data = {'data': {'RUN_ID': 'sample', 'DATA06_REPLAY_SPEED': '10'}}
        with patch.object(start.subprocess, 'check_output', return_value=json.dumps(data)), \
                patch.object(start.subprocess, 'run') as create:
            with patch.object(start, 'verify_airflow_access') as verify:
                start.launch(start.parse_args([*options, '--policy', str(self.output), '--start']))
                verify.assert_called_once_with(start.KUBE, 'sample', '10')
        create.assert_called_once()
        job = json.loads(create.call_args.kwargs['input'])
        pod = job['spec']['template']['spec']
        self.assertEqual(pod['initContainers'], [{'name': 'verify-full-input'}])
        env = {i['name']: i['value'] for i in pod['containers'][0]['env']}
        self.assertEqual(env, {'RUN_ID': 'sample', 'DATA06_REPLAY_SPEED': '10',
                               'DATA06_REPLAY_END_UTC': '2019-12-03T22:00:00Z'})

    def test_retraining_rejects_early_stop_and_unrecognized_commands(self):
        for flag in ('--end=2019-12-01T00:00:00Z', '--speed=10', '--max-events', '--no-day-pause'):
            self.make_job(['python3', '-m', 'reco.replay_parquet'], ['events.parquet', '--remote-control', flag])
            with self.assertRaises(ValueError):
                start.configure_retraining(start.long_job(self.job, 'sample'), '15')
        self.make_job(['bash', '/opt/data06/scripts/start_long_replay.sh'], [])
        with self.assertRaises(ValueError):
            start.configure_retraining(start.long_job(self.job, 'sample'), '15')

    def test_retraining_refuses_changed_configmap_speed_before_creation(self):
        self.make_job(['bash', '/opt/data06/scripts/start_rehearsal.sh'], [])
        job = start.long_job(self.job, 'sample')
        start.configure_retraining(job, '10')
        data = {'data': {'RUN_ID': 'sample', 'DATA06_REPLAY_SPEED': '15'}}
        with patch.object(start.subprocess, 'check_output', return_value=json.dumps(data)), \
                patch.object(start.subprocess, 'run') as create:
            with self.assertRaisesRegex(ValueError, 'speed'):
                start.submit('sample', job, '10')
            create.assert_not_called()

    def test_template_submission_validates_bound_workload(self):
        root = self.policy.parent
        path = root/'releases/sample/workload.parquet'
        path.parent.mkdir(parents=True)
        job = Path(start.__file__).with_name('job.yaml').read_text()
        image = yaml.safe_load(job)['spec']['template']['spec']['containers'][0]['image']
        run = dict(RUN_ID='sample', ACTION_TOPIC='in', REFINED_TOPIC='out', DATA06_REPLAY_SPEED='10')
        maps = {'redis-consumer-run': run, 'nov-full-20261212-run': run.copy(),
                'airflow-training': {'REPLAY_RUN_ID': 'sample'}, 'pipeline-config': {'KAFKA_BOOTSTRAP_SERVERS': 'test:9092'},
                'replay-template': {'image': image, 'job.yaml': job}}
        env = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name='redis-consumer-run', key=k))) for k in run]
        env.append(dict(name='KAFKA_BOOTSTRAP_SERVERS', value='test:9092'))
        consumer = dict(name='redis-consumer', env=env)
        objects = {k: dict(data=v) for k, v in maps.items()}
        objects['redis-consumer'] = dict(spec=dict(template=dict(spec=dict(containers=[consumer]))))
        objects['delta-state'] = dict(status=dict(phase='Bound'))

        def submit():
            start.submit('sample', None, delta_root=root)

        with patch.object(start.subprocess, 'check_output', side_effect=lambda cmd: json.dumps(objects[cmd[-3]])), \
                patch.object(start.subprocess, 'run') as create:
            with self.assertRaises(FileNotFoundError):
                submit()
            for raw in (b'', b'not-a-parquet', b'PAR1bad0000PAR1'):
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    submit()
            path.write_bytes(b'PAR1fixture'+(7).to_bytes(4, 'little')+b'PAR1')
            for name in ('airflow-training', 'nov-full-20261212-run', 'redis-consumer-run'):
                with patch.dict(maps[name], {'RUN_ID': 'other', 'REPLAY_RUN_ID': 'other'}), self.assertRaises(ValueError):
                    submit()
            with patch.dict(objects['delta-state']['status'], phase='Pending'), self.assertRaises(ValueError):
                submit()
            create.assert_not_called()
            submit()
            create.assert_called_once()
            pod = json.loads(create.call_args.kwargs['input'])['spec']['template']['spec']
            check, = pod['initContainers']
            self.assertEqual(check['image'], image)
            self.assertEqual(check['volumeMounts'], pod['containers'][0]['volumeMounts'])
            self.assertEqual(check['env'], [dict(name='RUN_ID', value='sample')])


class ReplayLink(unittest.TestCase):
    def setUp(self):
        import release_lock
        self.run = dict(RUN_ID='nov-new', DATA06_REPLAY_SPEED='10', ACTION_TOPIC='action',
                        REFINED_TOPIC='refined', DATA06_DECISION_ID_RETENTION_SECONDS='10800',
                        DATA06_STARTING_OFFSETS_JSON='{"action":{"0":0},"refined":{"0":21}}')
        self.training = dict(ML_REQUIRE_CUTOFF_MANIFESTS='1', MLFLOW_EXPERIMENT_ID='1', REPLAY_RUN_ID='old')
        self.objects = {'jobs': {'items': []}, 'pods': {'items': []},
                        'redis-consumer': dict(metadata=dict(generation=2), spec=dict(replicas=0),
                                               status=dict(observedGeneration=2))}
        slots = dict.fromkeys(release_lock.SLOTS, 'reviewed')
        for name, data in [('nov-new-run', self.run), (start.SHARED, dict(RUN_ID='old', EXTRA='keep')),
                           (start.TRAINING, self.training), ('pipeline-config', dict(KAFKA_BOOTSTRAP_SERVERS='k:9092')),
                           (release_lock.NAME, dict(slots, owner=release_lock.SCHEMA))]:
            self.objects[name] = dict(metadata=dict(uid=name, resourceVersion='v1'), data=data)
        base = dict(name='base', envFrom=[dict(configMapRef=dict(name=k)) for k in ('airflow-config', start.TRAINING)])
        template = yaml.safe_dump(dict(spec=dict(containers=[base])))
        self.objects['airflow-executor'] = dict(metadata={}, data={'pod_template_file.yaml': template})
        self.objects['nov-new-run']['immutable'] = True
        self.enterContext(patch.object(start.subprocess, 'check_output', side_effect=self.read))
        self.writes = self.enterContext(patch.object(start.subprocess, 'run', side_effect=self.write))

    def read(self, cmd):
        name = cmd[cmd.index('get')+1]
        if name not in ('jobs', 'pods'):
            name = cmd[cmd.index('get')+2]
        return json.dumps(self.objects[name])

    def write(self, cmd, input, check):
        self.assertTrue(check)
        ops = json.loads(input)
        if 'create' in cmd:
            self.assertEqual(ops['kind'], 'ConfigMap')
            key = ops['metadata']['name']
            self.assertNotIn(key, self.objects)
            self.objects[key] = ops
            return
        self.assertIn('patch', cmd)
        obj = self.objects[cmd[cmd.index('patch')+2]]
        self.assertEqual([op['op'] for op in ops[:2]], ['test', 'test'])
        for op in ops:
            _, section, key = op['path'].split('/')
            if op['op'] == 'test':
                self.assertEqual(obj[section][key], op['value'])
            else:
                self.assertEqual(section, 'data')
                if op['op'] == 'remove':
                    del obj['data'][key]
                else:
                    obj['data'][key] = op['value']

    def sync(self):
        start.sync_new(start.KUBE, 'nov-new', '10', 'reviewed')

    def rollout(self):
        dep = start.consumer_patch('nov-new')
        dep['metadata']['generation'] = 3
        dep['spec']['replicas'] = 3
        dep['status'] = dict(observedGeneration=3, replicas=3, availableReplicas=3,
                             readyReplicas=3, updatedReplicas=3)
        env = dep['spec']['template']['spec']['containers'][0]['env']
        env.append(dict(name='KAFKA_BOOTSTRAP_SERVERS', value='k:9092'))
        self.objects['redis-consumer'] = dep
        return dep

    def verify(self):
        start.verify_link(start.KUBE, 'nov-new', self.run, '10')

    def test_split_jenkins_contract(self):
        import policy_checks
        self.run.update(TEAM5_SPLIT_TRAINING='1', DATA06_REPLAY_START_UTC=start.SHORT_START)
        data = {**self.training, **start.bindings('nov-new', self.run, '10')[start.TRAINING]}
        self.assertTrue(policy_checks.runtime_valid(data))
        for bad in (dict(TRAINING_SOURCE='/other'), dict(ML_EXPECTED_TRAINING_SOURCE='fake'),
                    dict(ML_REPLAY_COLLECT_CONFIG=''), dict(ML_REPLAY_AUTO_EXPORT='0')):
            self.assertFalse(policy_checks.runtime_valid({**data, **bad}))

    def test_new_split_link(self):
        self.run.update(TEAM5_SPLIT_TRAINING='1', DATA06_REPLAY_START_UTC='2019-11-26T23:50:00Z')
        self.objects['airflow-config'] = dict(metadata={}, data=dict(ML_RETRAINING_OUTPUT_ROOT='/opt/airflow/shared/retraining'))
        self.sync()
        self.assertEqual(self.training['TRAINING_SOURCE'], '/opt/airflow/shared/retraining/input/nov-full-20261212')
        self.assertTrue(self.training['ML_REPLAY_COLLECT_CONFIG'].endswith('/plans/nov-new.json'))
        self.assertEqual(self.training['ML_REPLAY_AUTO_EXPORT'], '1')
        self.assertEqual(self.training['ML_REPLAY_MATERIALS_SHA256_PATH'],
                         self.training['ML_REPLAY_MATERIALS_PATH'] + '.sha256')
        self.rollout()
        self.verify()
        with patch.dict(self.training, TRAINING_SOURCE='/other'), self.assertRaises(ValueError):
            self.verify()

    def test_split_mode_is_pinned(self):
        self.run.update(TEAM5_SPLIT_TRAINING='1', DATA06_REPLAY_START_UTC=start.SHORT_START)
        args = start.parse_args(['nov-new', '--new-run', '--policy', 'unused', '--long-job', 'job',
                                 '--start-date', '2019-11-26', '--sync-owner', 'reviewed'])
        with self.assertRaisesRegex(ValueError, 'mode differs'):
            start.select_new_run(args)
        args.split_training = True
        start.select_new_run(args)
        args.start_date = '2019-11-27'
        with self.assertRaisesRegex(ValueError, 'first split'):
            start.select_new_run(args)
        self.writes.assert_not_called()

    def test_split_conflicts_before_reservation(self):
        self.run.update(TEAM5_SPLIT_TRAINING='1', DATA06_REPLAY_START_UTC='2019-11-26T23:50:00Z')
        config = dict(ML_RETRAINING_OUTPUT_ROOT='/old')
        self.objects['airflow-config'] = dict(metadata={}, data=config)
        with self.assertRaises(ValueError):
            self.sync()
        config['ML_RETRAINING_OUTPUT_ROOT'] = '/opt/airflow/shared/retraining'
        with patch.dict(self.training, ML_REPLAY_CATALOG_ROOT='/old'), self.assertRaises(ValueError):
            self.sync()
        with patch.dict(self.run, DATA06_REPLAY_START_UTC='other'), self.assertRaises(ValueError):
            self.sync()
        self.writes.assert_not_called()

    def test_new_sync_preserves_other_fields(self):
        self.sync()
        self.assertEqual(self.writes.call_count, 3)
        self.assertEqual(self.objects[start.SHARED]['data']['EXTRA'], 'keep')
        self.assertEqual(self.training, dict(ML_REQUIRE_CUTOFF_MANIFESTS='1', MLFLOW_EXPERIMENT_ID='1',
                                             REPLAY_RUN_ID='nov-new', REPLAY_INTERVAL_HOURS='6',
                                             REPLAY_FIRST_CUTOFF_UTC='2019-11-27T00:00:00Z'))
        with self.assertRaisesRegex(ValueError, 'Existing'):
            self.sync()
        self.assertEqual(self.writes.call_count, 3)
        self.rollout()
        self.verify()

    def test_new_link_does_not_touch_trial_or_existing_run_settings(self):
        protected = ('trial-279-templates', 'trial-279-dag-source', 'airflow-dag', 'nov-full-20261212-run')
        for name in protected:
            self.objects[name] = dict(data={'keep': name})
        self.sync()
        for name in protected:
            self.assertEqual(self.objects[name], dict(data={'keep': name}))
        with self.assertRaisesRegex(ValueError, 'Reserved'):
            start.select_new_run(start.parse_args(['nov-full-20261212', '--new-run', '--policy', 'unused',
                                                  '--start-date', '2019-11-27']))

    def test_no_manual_bypass_of_new_run_preflight(self):
        self.run.update(DATA06_REPLAY_SPEED='15', TEAM5_BATCH_BACKLOG_CHECK=backlog('nov-new', False))
        with self.assertRaisesRegex(ValueError, 'new-run'):
            start.submit('nov-new', {'spec': {}}, '15')
        self.writes.assert_not_called()

    def test_approved_fast_run_links_and_preserves_source(self):
        self.run.update(DATA06_REPLAY_SPEED='15', TEAM5_BATCH_BACKLOG_CHECK=backlog('nov-new'))
        source = self.run.copy()
        args = start.parse_args(['nov-new', '--new-run', '--policy', 'unused', '--long-job', 'job',
                                 '--start-date', '2019-11-27', '--sync-owner', 'reviewed'])
        start.select_new_run(args)
        self.assertEqual((args.retraining_speed, args.end_date), ('15', '2019-12-04'))
        start.sync_new(start.KUBE, 'nov-new', args.retraining_speed, 'reviewed')
        self.assertEqual(self.objects[start.SHARED]['data']['DATA06_REPLAY_SPEED'], '15')
        self.assertEqual(self.training['REPLAY_RUN_ID'], 'nov-new')
        self.assertEqual(self.run, source)
        self.rollout()
        start.verify_link(start.KUBE, 'nov-new', self.run, '15')
        self.objects['nov-new-run']['metadata']['uid'] = 'replaced'
        with self.assertRaisesRegex(ValueError, 'reservation'):
            start.verify_link(start.KUBE, 'nov-new', self.run, '15')

    def test_fast_run_requires_matching_pass_and_sufficient_retention(self):
        self.run.update(DATA06_REPLAY_SPEED='15')
        for evidence in [None, backlog('other'), backlog('nov-new', False), backlog('nov-new')]:
            changes = {} if evidence is None else {start.BACKLOG: evidence}
            if evidence == backlog('nov-new'):
                changes['DATA06_DECISION_ID_RETENTION_SECONDS'] = '9000'
            with patch.dict(self.run, changes), self.assertRaises(ValueError):
                start.sync_new(start.KUBE, 'nov-new', '15', 'reviewed')
        self.writes.assert_not_called()

    def test_stale_or_partial_rollout(self):
        self.sync()
        dep = self.rollout()
        with patch.dict(dep['status'], readyReplicas=2), self.assertRaises(ValueError):
            self.verify()
        with patch.dict(self.training, REPLAY_INTERVAL_HOURS='12'), self.assertRaises(ValueError):
            self.verify()
        entry = dep['spec']['template']['spec']['containers'][0]['env'][0]
        entry['valueFrom']['configMapKeyRef']['name'] = 'nov-full-20261212-run'
        with self.assertRaisesRegex(ValueError, 'mixed'):
            self.verify()

    def test_no_writes_during_activity_or_stale_lock(self):
        with patch.dict(self.objects['redis-consumer']['spec'], replicas=3), self.assertRaises(ValueError):
            self.sync()
        pod = dict(status=dict(phase='Running'))
        with patch.dict(self.objects['pods'], items=[pod]), self.assertRaises(ValueError):
            self.sync()
        with self.assertRaises(RuntimeError):
            start.sync_new(start.KUBE, 'nov-new', '10', 'another')
        self.writes.assert_not_called()

    def test_history_blocks_reuse(self):
        job = dict(metadata=dict(name='event-replay-nov-new'), spec=dict(template=dict(spec=dict(containers=[]))),
                   status=dict(conditions=[dict(type='Complete', status='True')]))
        self.objects['jobs']['items'].append(job)
        with self.assertRaisesRegex(ValueError, 'Existing'):
            self.sync()
        self.writes.assert_not_called()

    def test_invalid_fresh_inputs(self):
        for k, v in [('DATA06_STARTING_OFFSETS_JSON', '{}'), ('REFINED_TOPIC', 'action'),
                     ('RUN_ID', 'other'), ('DATA06_REPLAY_SPEED', '15')]:
            with patch.dict(self.run, {k: v}), self.assertRaises(ValueError):
                self.sync()
        self.writes.assert_not_called()

    def test_rejected_training_write_restores_shared_settings(self):
        def fail(cmd, input, check):
            if 'airflow-training' in cmd:
                raise start.subprocess.CalledProcessError(1, cmd)
            self.write(cmd, input, check)

        self.writes.side_effect = fail
        with self.assertRaises(start.subprocess.CalledProcessError):
            self.sync()
        self.assertEqual(self.objects[start.SHARED]['data'], dict(RUN_ID='old', EXTRA='keep'))
        self.assertEqual(self.training['REPLAY_RUN_ID'], 'old')

    def test_timeout_after_training_write_does_not_restore_only_redis(self):
        def timeout(cmd, input, check):
            self.write(cmd, input, check)
            if 'airflow-training' in cmd:
                raise start.subprocess.TimeoutExpired(cmd, 20)

        self.writes.side_effect = timeout
        with self.assertRaises(start.subprocess.TimeoutExpired):
            self.sync()
        self.assertEqual(self.objects[start.SHARED]['data']['RUN_ID'], 'nov-new')
        self.assertEqual(self.training['REPLAY_RUN_ID'], 'nov-new')

    def test_linked_start_requires_released_lock(self):
        self.sync()
        self.rollout()
        job = dict(spec=dict(template=dict(spec=dict(containers=[dict(name='producer')]))))
        with self.assertRaises(RuntimeError):
            start.submit('nov-new', job, '10', linked=True)
        import release_lock
        fields = self.objects[release_lock.NAME]['data']
        fields.update(dict.fromkeys(release_lock.PIPELINE, ''))
        with patch.object(start.subprocess, 'run') as create:
            with patch.object(start, 'verify_airflow_access', side_effect=RuntimeError('denied')):
                with self.assertRaisesRegex(RuntimeError, 'denied'):
                    start.submit('nov-new', job, '10', linked=True)
                create.assert_not_called()
            with patch.object(start, 'verify_airflow_access') as verify:
                start.submit('nov-new', job, '10', linked=True)
                verify.assert_called_once_with(start.KUBE, 'nov-new', '10')
            create.assert_called_once()
            self.assertIn('nov-new', create.call_args.kwargs['input'].decode())
