"""Offline shared-image scope and Kafka journal tests."""
import os
import unittest
from unittest.mock import patch

from test_release import SHA, detect_changes, receipt, release, persist_scope
import gitops_main
import live_guard
import pending_cd
import success

LIVE = 'live-decision'
REDIS = 'redis-consumer'
ALL = [REDIS, 'replay', LIVE]


class LiveCD(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CD_GITOPS_ENABLED='true', CD_STREAM_ENABLED='true',
                                     CD_STREAM_RUN_ID='replay-a', CD_LIVE_DECISION_RUN_ID='demo',
                                     CD_GITOPS_IMAGE_APPS=','.join(ALL)))
        self.candidate = dict(receipt(REDIS), gitops_revision='b'*40)
        self.entry = self.candidate['images']['data06']
        self.entry['targets'] = [LIVE]

    def scope(self, *files, carry=None, full=False):
        apps = {'feedback-bronze-1216': 'apps/feedback'}
        plan = detect_changes.plan(files, detect_changes.load_rules(), gitops_apps=apps, carry=carry, full=full)
        return plan['cd_candidates']['images']['data06']

    def test_first_start_is_bound_to_dormant_image_and_frozen_offsets(self):
        container = dict(name=LIVE, image=self.entry['image'], command=['python3', '-u', '/opt/data06/live_decision.py'])
        spec = dict(replicas=0, strategy={'type': 'Recreate'}, template=dict(spec=dict(containers=[container])))
        doc = dict(kind='Deployment', metadata=dict(name=LIVE, namespace='default'), spec=spec)
        window = dict(run='demo', image=container['image'], broker='a'*64, journal='live-judge-demo',
                      redis_lag=0, spark_lag=0, spark_stopped=True, isolation='read_committed', redis_db=1,
                      ingress_paused=True, checkpoint_preserved=True, spark_next={'0': 10})
        log = "LIVE_HANDOFF_CHECKED 10 state_changes 20\nLIVE_HANDOFF_VERIFIED {'0': 10}"
        self.assertEqual(live_guard.first_start(window, None, doc)[0], '--check-handoff')
        self.assertEqual(live_guard.first_start(window, log, doc)[0], '--retained-handoff')
        for change in (dict(image='other'), dict(spark_next={'0': 11}), dict(spark_stopped=False), dict(redis_lag=1)):
            with self.assertRaises(ValueError):
                live_guard.first_start(dict(window, **change), log, doc)
        spec['replicas'] = 1
        with self.assertRaises(ValueError):
            live_guard.first_start(window, log, doc)

    def test_active_writer_approval_is_independent_of_replay(self):
        import sys
        from test_release import ARGO
        with patch.object(sys, 'path', [str(ARGO.parent / 'config'), *sys.path]):
            import gitops_check
        labels = dict(app=LIVE)
        refs = dict.fromkeys(['RUN_ID', 'ACTION_TOPIC', 'REFINED_TOPIC'], 'live-web-20261214-run')
        refs['DATA06_DECISION_ID_RETENTION_SECONDS'] = 'nov-full-20261212-run'
        env = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name=v, key=k))) for k, v in refs.items()]
        env.extend([dict(name='KAFKA_BOOTSTRAP_SERVERS', value='192.168.0.237:9092,192.168.0.238:9092,192.168.0.239:9092'),
                    dict(name='LIVE_STATE_TOPIC', value='live-judge-$(RUN_ID)')])
        container = dict(name=LIVE, image=self.entry['image'], env=env,
                         command=['python3', '-u', '/opt/data06/live_decision.py'])
        pod = dict(containers=[container], automountServiceAccountToken=False)
        template = dict(metadata=dict(labels=labels), spec=pod)
        spec = dict(replicas=1, strategy=dict(type='Recreate'), template=template, selector=dict(matchLabels=labels))
        doc = dict(kind='Deployment', apiVersion='apps/v1', metadata=dict(name=LIVE, namespace='default'), spec=spec)
        pin = live_guard.active_contract(doc)
        with patch.dict(os.environ, CI_LIVE_ACTIVATION_SHA256=pin):
            gitops_check.live_decision([doc])
            os.environ['CD_STREAM_RUN_ID'] = 'replay-b'
            gitops_check.live_decision([doc])
            del os.environ['CD_STREAM_RUN_ID']
            gitops_check.live_decision([doc])
            for run in ('another', '', 'bad/run'):
                with patch.dict(os.environ, CD_LIVE_DECISION_RUN_ID=run), self.assertRaises(ValueError):
                    gitops_check.live_decision([doc])
            os.environ['CD_STREAM_RUN_ID'] = 'demo'
            del os.environ['CD_LIVE_DECISION_RUN_ID']
            with self.assertRaises(ValueError):
                gitops_check.live_decision([doc])
            spec['replicas'] = 0
            gitops_check.live_decision([doc])

    def test_pending_settings_pin_both_identities(self):
        before = pending_cd.settings()
        for name in ('CD_LIVE_DECISION_RUN_ID', 'CD_STREAM_RUN_ID'):
            with patch.dict(os.environ, {name: 'changed'}):
                self.assertNotEqual(before, pending_cd.settings())

    def test_retained_handoff(self):
        ends = {'0': 5, '1': 13}
        check = live_guard.handoff_args(ends)
        self.assertEqual(check[:2], ['--check-handoff', '--retained-handoff'])
        log = "LIVE_HANDOFF_CHECKED 18 state_changes 1\nLIVE_HANDOFF_VERIFIED {'1': 13, '0': 5}"
        self.assertEqual(live_guard.handoff_args(ends, log), check[1:])
        for invalid in ({}, {'1': 13}, {'0': -1}, {'0': True}, {'0': 0}):
            with self.assertRaises(ValueError):
                live_guard.handoff_args(invalid)
        for bad in (log + '\nLIVE_COMMITTED 1', log.replace('13', '12'), log.replace('CHECKED', 'FAILED')):
            with self.assertRaises(ValueError):
                live_guard.handoff_args(ends, bad)

    def test_live_redis_scope_requires_its_own_gitops_path(self):
        app = 'live-redis-consumer'
        apps = {'feedback-bronze-1216': 'apps/feedback', app: 'apps/' + app}
        rules = detect_changes.load_rules()

        def scope(filename, mapping):
            plan = detect_changes.plan(['data-pipeline/data06/' + filename], rules, gitops_apps=mapping)
            return plan['cd_candidates']['images']['data06']

        for source in ('redis_kafka.py', 'redis_recovery_ready.py'):
            self.assertEqual(scope(source, apps), [REDIS, app])
            self.assertEqual(scope(source, {**apps, app: 'apps/redis-consumer'}), [REDIS])
        self.assertEqual(scope('live_decision.py', apps), [LIVE])
        self.assertEqual(scope('refined.py', apps), [*ALL, app])
        self.assertEqual(scope('redis_kafka.py', None), [REDIS, 'replay'])

    def test_scope(self):
        live = 'data-pipeline/data06/live_decision.py'
        redis = 'data-pipeline/data06/redis_kafka.py'
        replay = 'data-pipeline/reco/kafka_replay.py'
        self.assertEqual(self.scope(live), [LIVE])
        self.assertEqual(self.scope(live.replace('decision', 'recovery')), [LIVE])
        self.assertEqual(self.scope(redis), [REDIS])
        self.assertEqual(self.scope(replay), ['replay'])
        self.assertEqual(self.scope(live, redis), [REDIS, LIVE])
        self.assertEqual(self.scope(live, replay), ['replay', LIVE])
        self.assertEqual(self.scope(live, 'data-pipeline/data06/refined.py'), ALL)
        self.assertEqual(self.scope(full=True), ALL)
        carry = dict(images={'data06': [LIVE]}, manifests=[])
        self.assertEqual(self.scope(carry=carry), [LIVE])
        self.assertEqual(self.scope(redis, carry=carry), [REDIS, LIVE])

    def plan(self, enabled=True):
        return release.build_plan(self.candidate, feedback=True, streams=enabled, profile='spark-nov-full')

    def test_promotion_and_receipts(self):
        root = persist_scope(self, self.candidate)
        plan = self.plan()
        self.assertEqual(list(plan['applications']), [LIVE])
        self.assertEqual(self.plan(False)['applications'][LIVE]['action'], 'hold-stream')
        self.assertEqual(pending_cd.intents(self.candidate), ({'data06': {LIVE}}, set()))
        self.assertEqual(success.undeployed(root, root / 'cd', SHA, set())['images'], {'data06': [LIVE]})
        os.environ['CD_GITOPS_IMAGE_APPS'] = REDIS
        self.assertEqual(self.plan()['applications'][LIVE]['action'], 'hold-cutover')
        self.assertFalse(pending_cd.eligible(self.candidate))

    def test_scope_tampering(self):
        persist_scope(self, self.candidate)
        for bad in ([], [LIVE, LIVE], [LIVE, REDIS], [REDIS], ['backend']):
            self.entry['targets'] = bad
            with self.assertRaises(ValueError):
                self.plan()
        self.entry['targets'] = [LIVE]
        self.entry['image'] = self.entry['image'][:-1] + 'a'
        with self.assertRaises(ValueError):
            self.plan()

    def test_reject_omission(self):
        self.entry['targets'] = ALL
        persist_scope(self, self.candidate)
        self.entry['targets'] = [LIVE]
        with self.assertRaises(ValueError):
            self.plan()

    def test_gitops_patch(self):
        root = persist_scope(self, self.candidate).resolve()
        directory = root / 'apps' / LIVE
        directory.mkdir(parents=True)
        (directory / 'kustomization.yaml').write_text('resources: [deployment.yaml]')
        image = self.entry['image']
        old = image[:-1] + 'b'
        file = directory / 'deployment.yaml'
        file.write_text('kind: Deployment\nmetadata: {name: live-decision}\nspec:\n  template:\n'
                        '    spec:\n      containers:\n      - name: live-decision\n        image: ' + old)
        self.assertEqual(gitops_main.update(root, self.plan()['applications']), ['apps/live-decision/deployment.yaml'])
        self.assertIn(image, file.read_text())

    def test_cursor_and_rollback(self):
        report = dict(contract=['demo', *live_guard.TOPICS, 1, 60000, 'demo-kafka-judge'],
                      broker='a'*64, run='demo', owner='10.0.0.1', journal='live-judge-demo',
                      topic=live_guard.TOPICS[0], output=live_guard.TOPICS[1],
                      bounds=[[0, 10]], cursor=[10, 100, {'0': 10}])
        current = live_guard.cursor(report, report['owner'])
        self.assertTrue(current['caught_up'])
        for change in (dict(run='other'), dict(owner='other'), dict(bounds=[[0, 9]]), dict(bounds=[[11, 12]])):
            with self.assertRaises(ValueError):
                live_guard.cursor(dict(report, **change), report['owner'])
        lag = live_guard.cursor(dict(report, bounds=[[0, 11]]), report['owner'])
        self.assertFalse(lag['caught_up'])
        with patch.object(live_guard, 'snapshot', return_value=current):
            live_guard.verify(None, None, current)
            with self.assertRaises(ValueError):
                live_guard.verify(None, None, dict(current, cursor=[9, 100, {'0': 9}]))

    def test_ready_single_writer_and_protected_jobs(self):
        from unittest.mock import Mock
        cd = Mock()
        old = dict(spec=dict(replicas=0))
        current = dict(spec=dict(replicas=1, strategy={'type': 'Recreate'}))
        pod = dict(metadata=dict(name='live-abc', uid='001', labels={'app': LIVE}),
                   spec=dict(containers=[dict(name=LIVE)]),
                   status=dict(podIP='10.1.2.3', phase='Running', conditions=[dict(type='Ready', status='True')]))
        report = dict(contract=['demo', *live_guard.TOPICS, 1, 60000, 'demo-kafka-judge'],
                      broker='a'*64, run='demo', owner='10.1.2.3', journal='live-judge-demo',
                      topic=live_guard.TOPICS[0], output=live_guard.TOPICS[1],
                      bounds=[[0, 10]], cursor=[10, 100, {'0': 10}])
        cd.get.side_effect = [dict(items=[]), old, dict(items=[]), current, dict(items=[pod])]
        probe = Mock(return_value=report)
        self.assertTrue(live_guard.verify(cd, probe)['caught_up'])
        probe.assert_called_once_with(cd, LIVE, LIVE, LIVE, script='live_probe.py', pod='live-abc')
        cd.get.side_effect = [dict(items=[]), dict(spec=dict(replicas=1))]
        with self.assertRaises(ValueError):
            live_guard.verify(cd, probe)
        image = self.entry['image']
        pod['spec']['containers'][0]['image'] = image
        pod['status']['containerStatuses'] = [{'imageID': image}]
        current['spec']['template'] = {'spec': pod['spec']}
        items = [dict(old, kind='Deployment', metadata=dict(name='live-spark-decision')),
                 dict(current, kind='Deployment', metadata=dict(name=LIVE)), dict(pod, kind='Pod')]
        receipt = dict(run='demo', image=image, broker='a'*64, journal=report['journal'],
                       redis_lag=0, spark_lag=0, spark_stopped=True, isolation='read_committed', redis_db=1, ingress_paused=True,
                       checkpoint_preserved=True, spark_next={'0': 10},
                       check_log="LIVE_HANDOFF_CHECKED 10 state_changes 20\nLIVE_HANDOFF_VERIFIED {'0': 10}")
        proof = dict(report=report, uid='001', revision=SHA, handoff=receipt)
        for key, value in [('spark_lag', 1), ('spark_stopped', False), ('redis_lag', 1), ('image', 'other'), ('run', 'other'), ('spark_next', {'0': 9}),
                           ('isolation', 'read_uncommitted'), ('checkpoint_preserved', False),
                           ('check_log', ''), ('ingress_paused', False), ('redis_db', 0)]:
            with self.subTest(field=key), self.assertRaises(ValueError):
                live_guard.activation(items, dict(proof, handoff=dict(receipt, **{key: value})), SHA)
        live_guard.activation(items, proof, SHA)
        with patch.dict(old['spec'], replicas=1), self.assertRaises(ValueError):
            live_guard.activation(items, proof, SHA)
        with self.assertRaises(ValueError):
            live_guard.activation(items + [dict(kind='Pod', metadata=dict(labels=dict(app='live-spark-decision')))], proof, SHA)
        with self.assertRaises(ValueError):
            live_guard.activation(items + [items[-1]], proof, SHA)
        for field in ('uid', 'revision'):
            with self.assertRaises(ValueError):
                live_guard.activation(items, dict(proof, **{field: 'other'}), SHA)
        with patch.object(live_guard.job_guard, 'blocking', return_value=['job']):
            cd.get.side_effect = [dict(items=[])]
            with self.assertRaisesRegex(ValueError, 'Protected'):
                live_guard.verify(cd, probe)

    def test_read_only_journal(self):
        from unittest.mock import Mock
        import live_probe
        kafka = Mock()
        kafka.KafkaError._PARTITION_EOF = 2
        end = Mock()
        end.error.return_value.code.return_value = 2
        end.offset.return_value = 4
        row = Mock()
        row.error.return_value = None
        row.key.return_value = b'cursor'
        row.value.return_value = b'[1,2,{"0":1}]'
        client = Mock()
        client.get_watermark_offsets.return_value = (0, 4)
        client.poll.side_effect = [row, end]
        rows = live_probe.journal_records(client, 'live-judge-demo', kafka)
        self.assertEqual(rows[b'cursor'], [1, 2, {'0': 1}])
        client.commit.assert_not_called()
        client.subscribe.assert_not_called()
        end.offset.return_value = 3
        client.poll.side_effect = [end]
        with self.assertRaises(ValueError):
            live_probe.journal_records(client, 'live-judge-demo', kafka)

    def test_partial_cd_retains_only_unapplied_targets(self):
        self.entry['targets'] = ALL
        root = persist_scope(self, self.candidate)
        os.environ['CD_GITOPS_IMAGE_APPS'] = LIVE
        plan = self.plan()
        self.assertEqual(pending_cd.discord_approval.approval_fields(plan)[1], LIVE)
        events = [dict(event='candidate', revision=SHA),
                  dict(event='verified', app=LIVE, state={LIVE: {LIVE: self.entry['image']}})]
        deployed = success.deployed(self.candidate, plan, events)
        self.assertEqual(set(deployed), {LIVE})
        (root / 'cd').mkdir()
        success.update(root / 'cd', 'cd', 1, deployed)
        missing = success.undeployed(root, root / 'cd', SHA, set())
        self.assertEqual(missing['images'], {'data06': [REDIS, 'replay']})
        self.assertEqual(self.scope(carry=missing), [REDIS, 'replay'])
