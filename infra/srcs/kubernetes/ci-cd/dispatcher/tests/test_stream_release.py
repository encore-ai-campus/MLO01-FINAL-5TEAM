"""Exercise stream release with synthetic receipts and no SSH or real data access."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml
from test_release import ARGO, application, receipt, release, existing
import stream_guard as guard
import stream_probe as probe
import policy_checks
import rollout
import runtime_code


def deployment(name):
    path = {'spark': 'spark/decision.yaml', 'delta': 'delta/deployment.yaml',
            'redis-consumer': 'redis-consumer/deployment.yaml'}[name]
    doc = next(d for d in yaml.safe_load_all((release.K8S / path).read_bytes()) if d['kind'] == 'Deployment')
    doc['metadata']['generation'] = 3
    doc['status'] = dict(replicas=1, updatedReplicas=1, availableReplicas=1, readyReplicas=1, observedGeneration=3)
    return doc


def context(app):
    doc = deployment(app)
    container = doc['spec']['template']['spec']['containers'][0]
    maps = {}
    for env in container['env']:
        ref = env.get('valueFrom', {}).get('configMapKeyRef')
        if ref:
            maps.setdefault(ref['name'], {'data': {}})['data'][ref['key']] = ref['key']
    values = guard.resolved(container, maps)
    identity = ['RUN_ID-redis-group', 'REFINED_TOPIC'] if app == 'redis-consumer' else ['uri', 'query']
    state = dict(identity=identity, positions={'0': 17}, run='RUN_ID',
                 env={k: probe.fingerprint(v) for k, v in values.items() if v is not None})
    return dict(app=app, desired=doc, live=deepcopy(doc), maps=maps, jobs=[], probe=state,
                expected_run='RUN_ID', image=container['image'], phase='before')


class Guard(unittest.TestCase):
    def test_mounted_delta_code_and_runtime_options(self):
        files = ('refined.py', 'delta_memory.py', 'feature_history.py')
        mounts = [dict(mountPath='/opt/data06/' + f, readOnly=True) for f in files]
        driver = dict(volumeMounts=mounts)
        client = Mock()
        client.get.return_value = {'spec': {'template': {'spec': {'containers': [driver]}}}}
        values = {'RUN_ID': 'local', 'DATA06_CHECKPOINT_ROOT': 's3a://fixture',
                  'DATA06_DELTA_HISTORY_MAX_ROWS': '64000', 'UNRELATED': 'omit'}
        with patch.object(probe, 'os', Mock(environ=values)), patch.object(
                probe, 'checkpoint', return_value={}), patch.object(
                probe, 'Path', return_value=release.ROOT/'data-pipeline/data06'), patch('builtins.print') as output:
            probe.main('delta', 'mounted')
        result = json.loads(output.call_args.args[0])
        self.assertNotIn('UNRELATED', result['env'])
        self.assertEqual(result['env']['DATA06_DELTA_HISTORY_MAX_ROWS'], probe.fingerprint('64000'))
        with patch.object(os, 'environ', {'CD_GITOPS_ENABLED': 'true'}), patch.object(
                policy_checks, 'probe', side_effect=lambda *a, **kw: deepcopy(result)):
            args = (client, 'delta', 'delta-loader', 'driver')
            self.assertNotIn('code', policy_checks.stream_state(*args))
            for f in files:
                with patch.dict(result['code'], {f: 'wrong'}), self.assertRaisesRegex(ValueError, 'runtime code'):
                    policy_checks.stream_state(*args)
            mounts.pop()
            with self.assertRaisesRegex(ValueError, 'runtime mounts'):
                policy_checks.stream_state(*args)

    def test_only_images_with_explicit_opt_in(self):
        result = receipt('spark', 'spark-decision', 'redis-consumer', feedback=True)
        apps = release.build_plan(result, streams=True, feedback=True, profile='spark-nov-full')['applications']
        self.assertEqual(apps['spark']['action'], 'inactive-profile')
        self.assertEqual({n for n, item in apps.items() if item['action'] == 'guarded'}, release.PENDING - {'spark'})
        result['images'] = {}
        result['manifests'] = ['delta']
        self.assertEqual(release.build_plan(result, feedback=False, streams=True)['applications']['delta']['action'],
                         'hold-stream')

    def test_run_config_and_recovery_drift(self):
        for app in ['redis-consumer', 'spark', 'delta']:
            args = context(app)
            guard.check(**args)
            for change in ['run', 'config', 'strategy', 'volume', 'identity', 'offsets', 'writer', 'command']:
                with self.subTest(app=app, change=change), self.assertRaises(ValueError):
                    test = deepcopy(args)
                    test['before'] = deepcopy(test['probe'])
                    spec = test['live']['spec']
                    if change == 'run':
                        test['expected_run'] = 'different'
                    if change == 'config':
                        test['maps']['redis-consumer-run']['data']['DATA06_STARTING_OFFSETS_JSON'] = '{}'
                    if change == 'strategy':
                        spec['strategy']['type'] = 'RollingUpdate'
                    if change == 'volume':
                        spec['template']['spec']['volumes'] = []
                    if change == 'identity':
                        test['probe']['identity'][0] = 'new-query'
                    if change == 'offsets':
                        test['probe']['positions']['0'] -= 1
                    if change == 'writer':
                        test['live']['status']['replicas'] = 2
                    if change == 'command':
                        spec['template']['spec']['containers'][0]['args'].append('--reset')
                    guard.check(**test)

    def test_matching_run_cannot_mix_topics(self):
        first = context('spark')['probe']
        second = context('redis-consumer')['probe']
        guard.same_input(first, second)
        second['env']['REFINED_TOPIC'] = 'different'
        with self.assertRaises(ValueError):
            guard.same_input(first, second)

    def test_active_and_paused_replay(self):
        for name in ['event-replay-nov-full', 'day-close-123', 'redis-db0-rebuild']:
            job = dict(metadata=dict(name=name), spec=dict(template=dict(metadata={}, spec={'containers': []})))
            self.assertTrue(guard.active([job]))
            job['status'] = {'conditions': [{'type': 'Complete', 'status': 'True'}]}
            self.assertFalse(guard.active([job]))

    def test_checkpoint_requires_matching_pin_commits_offsets_and_query(self):
        for app, name in probe.CHECKPOINTS.items():
            space = 'feedback' if app.startswith('feedback') else 'split'
            uri = 's3a://bucket/root/' + space + '/id/' + name
            pin = json.dumps(dict(namespace=space, checkpoint=uri))
            with patch.object(Path, 'read_bytes', return_value=pin.encode()), patch.object(probe, 'hadoop') as fs:
                fs.side_effect = [uri + '/commits/12\n', 'v1\n{}', '{"id":"query"}']
                self.assertEqual(probe.checkpoint(app, 'id', 's3a://bucket/root')['positions'], {'committed': 12})
                for inputs in [[''], [uri + '/commits/1\n', 'invalid']]:
                    fs.side_effect = inputs
                    with self.assertRaises(ValueError):
                        probe.checkpoint(app, 'id', 's3a://bucket/root')
                with self.assertRaises(ValueError):
                    probe.checkpoint(app, 'id', 's3a://bucket/different')

    def test_kafka_probe_never_subscribes_or_commits(self):
        client = Mock()
        partition = Mock(partition=0, offset=17, error=None)
        client.list_topics.return_value.topics = {'events': Mock(error=None, partitions={0: None})}
        client.committed.return_value = [partition]
        client.get_watermark_offsets.return_value = (10, 20)
        library = Mock()
        library.Consumer.return_value = client
        with patch.dict(sys.modules, confluent_kafka=library), patch.object(
                probe, 'os', Mock(environ={'REFINED_TOPIC': 'events', 'KAFKA_BOOTSTRAP_SERVERS': 'fixture'})):
            self.assertEqual(probe.kafka('demo')['positions'], {'0': 17})
            for offset in [-1001, 9, 21]:
                partition.offset = offset
                with self.assertRaises(ValueError):
                    probe.kafka('demo')
        client.subscribe.assert_not_called()
        client.commit.assert_not_called()
        self.assertFalse(library.Consumer.call_args.args[0]['enable.auto.commit'])

class RedisTransition(unittest.TestCase):
    def setUp(self):
        import redis_transition as transition
        self.check = transition.check
        self.image = 'seonghyeonjo2/final-project:data06-sha-1234567@sha256:' + '1'*64
        self.old = deployment('redis-consumer')
        self.old['spec']['replicas'] = 3
        p = self.old['spec']['template']['spec']
        c = p['containers'][0]
        c['image'] = transition.LEGACY
        c['envFrom'] = [{'configMapRef': {'name': 'redis-consumer-run'}}]
        self.new = deepcopy(self.old)
        self.c = self.new['spec']['template']['spec']['containers'][0]
        self.c['image'] = self.image
        p.setdefault('volumes', []).append(dict(name='code', configMap=dict(name=transition.CONFIG)))
        c.setdefault('volumeMounts', []).append(dict(name='code', mountPath='/opt/data06/redis_kafka.py',
                                                    subPath='redis_kafka.py', readOnly=True))
        self.inputs = dict(old=self.old, candidate=self.new, image=self.image, mounted=transition.OBSERVED)

    def test_transition_only_removes_code(self):
        previous = deepcopy(self.old)
        self.check(**self.inputs)
        self.assertEqual(previous, self.old)
        self.c['volumeMounts'].append(dict(name='extra', mountPath='/opt/data06'))
        with self.assertRaises(ValueError):
            self.check(**self.inputs)

    def test_detect_drift(self):
        for key, value in [('mounted', '0'*64), ('image', 'mutable'), ('candidate', self.old)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check(**dict(self.inputs, **{key: value}))
        self.c['env'].append(dict(name='DATA06_REDIS_GROUP_ID', value='trial'))
        with self.assertRaises(ValueError):
            self.check(**self.inputs)

    def test_reject_legacy_image_and_group_change(self):
        import redis_transition as transition
        self.c['image'] = transition.LEGACY
        with self.assertRaises(ValueError):
            self.check(**dict(self.inputs, image=transition.LEGACY))
        self.c['image'] = self.image
        for doc in (self.old, self.new):
            doc['spec']['template']['spec']['containers'][0]['env'].append(
                dict(name='DATA06_REDIS_GROUP_ID', value='trial'))
        with self.assertRaises(ValueError):
            self.check(**self.inputs)


class ServiceRunTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'CD_STREAM_RUN_ID': 'previous', 'CD_REPLAY_RUN_ID': 'eval-1',
            'CD_GITOPS_ENABLED': 'true', 'CD_LIVE_DECISION_RUN_ID': 'live',
        }, clear=True))
        self.drivers = {key: dict(metadata=dict(generation=3), spec=dict(replicas=0),
                                  status=dict(observedGeneration=3))
                        for key in ('spark-decision', 'delta-loader')}

    def get(self, kind, name):
        self.assertEqual(kind, 'deployment')
        return self.drivers[name]

    def test_replay_separate_from_drivers_and_feedback(self):
        for name in ('redis-consumer', 'day-close', 'replay'):
            self.assertEqual(guard.expected_run(name, self.get), 'eval-1')
        for name in ('spark', 'spark-nov-full', 'delta'):
            self.assertEqual(guard.expected_run(name, self.get), 'previous')
        self.assertEqual(guard.expected_run('feedback-bronze-1216', self.get), 'feedback-bronze-1216')
        with self.assertRaises(ValueError):
            guard.expected_run('live-decision', self.get)

    def test_unset_keeps_shared_run_but_invalid_never_falls_back(self):
        del os.environ['CD_REPLAY_RUN_ID']
        self.assertEqual(guard.expected_run('redis-consumer', None), 'previous')
        for value in ('', '  ', 'bad/id', 'current!', 'base', 'current', 'redis-consumer',
                      'nov-full-20261212', 'a' * 51, 'a' * 64):
            with patch.dict(os.environ, CD_REPLAY_RUN_ID=value), self.assertRaises(ValueError):
                guard.expected_run('redis-consumer', self.get)

    def test_split_requires_confirmed_parked_drivers(self):
        for obj in self.drivers.values():
            for field, change in [('spec', {'replicas': 1}), ('spec', {'paused': True}),
                                  ('status', {'observedGeneration': 2}), ('status', {'replicas': 1}),
                                  ('status', {'terminatingReplicas': 1}), ('metadata', {'deletionTimestamp': 'now'})]:
                with patch.dict(obj[field], change), self.assertRaises(ValueError):
                    guard.expected_run('redis-consumer', self.get)
        with self.assertRaises(ValueError):
            guard.expected_run('replay', None)

    def test_redis_split_checks_marker_and_airflow_identity(self):
        client = Mock(get=self.get)
        fields = ('RUN_ID', 'ACTION_TOPIC', 'REFINED_TOPIC', 'DATA06_REPLAY_SPEED',
                  'DATA06_DECISION_ID_RETENTION_SECONDS', 'DATA06_STARTING_OFFSETS_JSON')
        env = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name='redis-consumer-run', key=k))) for k in fields]
        spec = dict(containers=[dict(name='redis-consumer', env=env)])
        template = dict(metadata={}, spec=spec)
        live = dict(spec=dict(template=template))
        with self.assertRaisesRegex(ValueError, 'missing replay marker'):
            policy_checks.stream_run(client, 'redis-consumer', live)
        template['metadata']['annotations'] = {'team5.io/replay-run': 'eval-1'}
        client.kube.return_value = '"REPLAY_RUN_ID":"previous",'
        with self.assertRaisesRegex(ValueError, 'Airflow replay run differs'):
            policy_checks.stream_run(client, 'redis-consumer', live)
        client.kube.return_value = '"REPLAY_RUN_ID":"eval-1",'
        self.assertEqual(policy_checks.stream_run(client, 'redis-consumer', live), 'eval-1')
        env[-1]['valueFrom']['configMapKeyRef']['name'] = 'nov-full-20261212-run'
        with self.assertRaisesRegex(ValueError, 'mixed replay references'):
            policy_checks.stream_run(client, 'redis-consumer', live)

    def test_linked_run_length_boundary(self):
        with patch.dict(os.environ, CD_REPLAY_RUN_ID='a' * 50):
            self.assertEqual(guard.expected_run('replay', self.get), 'a' * 50)

    def image_evidence(self):
        data = dict(RUN_ID='eval-1', ACTION_TOPIC='raw', REFINED_TOPIC='refined', DATA06_REPLAY_SPEED='10',
                    DATA06_DECISION_ID_RETENTION_SECONDS='10800', DATA06_STARTING_OFFSETS_JSON='{}')
        env = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name='redis-consumer-run', key=k))) for k in data]
        template = dict(metadata={}, spec=dict(containers=[dict(name='redis-consumer', env=env)]))
        live = dict(metadata=dict(generation=1, name='redis-consumer'),
                    spec=dict(replicas=3, strategy=dict(type='Recreate'), template=template),
                    status=dict(observedGeneration=1, replicas=3, readyReplicas=3, availableReplicas=3, updatedReplicas=3))
        state = dict(group_verified=True, run='eval-1', positions={'0': 0, '1': 20, '2': 40},
                     identity=['eval-1-redis-group', 'refined'], env={k: guard.fingerprint(v) for k, v in data.items()})

        def get(kind, name, *args):
            if kind == 'configmap':
                if args:
                    return dict(items=[])
                self.assertEqual(name, 'redis-consumer-run')
                return dict(data=data)
            return live if name == 'redis-consumer' else self.get(kind, name)

        return Mock(get=get), live, state, data

    def test_unmarked_image_requires_unchanged_verified_fleet(self):
        client, live, state, data = self.image_evidence()
        self.assertEqual(policy_checks.stream_run(client, 'redis-consumer', live, state), 'eval-1')
        client.kube.assert_not_called()
        for obj, change in [(data, {'TEAM5_REPLAY_LINK': 'eval-1'}), (data, {'RUN_ID': 'another'}),
                            (live['status'], {'updatedReplicas': 2}), (state, {'group_verified': False}),
                            (state, {'positions': {}}), (state, {'positions': {'0': -1}}),
                            (state, {'run': 'unapproved'}), (state, {'identity': ['wrong', 'refined']})]:
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(ValueError):
                policy_checks.stream_run(client, 'redis-consumer', live, state)
        for key in data:
            with patch.dict(state['env'], {key: 'changed'}), self.assertRaises(ValueError):
                policy_checks.stream_run(client, 'redis-consumer', live, state)

    def test_fleet_evidence_cannot_override_stale_marker_or_mixed_sources(self):
        client, live, state, _ = self.image_evidence()
        template = live['spec']['template']
        with patch.dict(template['metadata'], annotations={'team5.io/replay-run': 'old'}):
            with self.assertRaisesRegex(ValueError, 'stale consumer rollout'):
                policy_checks.stream_run(client, 'redis-consumer', live, state)
        env = template['spec']['containers'][0]['env']
        env[1]['valueFrom']['configMapKeyRef']['name'] = 'nov-full-20261212-run'
        with self.assertRaisesRegex(ValueError, 'mixed replay references'):
            policy_checks.stream_run(client, 'redis-consumer', live, state)

    def test_image_change_may_not_add_a_replay_marker(self):
        import gitops_main
        client, live, state, _ = self.image_evidence()
        desired = deepcopy(live)
        desired['kind'] = 'Deployment'
        desired['spec']['template']['metadata']['annotations'] = {'team5.io/replay-run': 'eval-1'}
        client.remote.return_value = yaml.safe_dump(desired)
        with (patch.object(gitops_main.redis_handover, 'running'),
              patch.object(policy_checks, 'stream_state', return_value=state),
              self.assertRaisesRegex(RuntimeError, 'cannot change the replay marker')):
            gitops_main.stream(client, 'redis-consumer', 'revision', 'image')

    def test_replay_id_is_part_of_pending_approval(self):
        import pending_cd
        initial = pending_cd.settings()
        os.environ['CD_REPLAY_RUN_ID'] = 'next'
        self.assertNotEqual(initial, pending_cd.settings())


class RedisFleet(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(os, 'environ', dict(os.environ, CD_GITOPS_ENABLED='true',
                                                         CD_STREAM_RUN_ID='RUN_ID')))
        self.args = context('redis-consumer')
        for doc in (self.args['desired'], self.args['live']):
            doc['spec']['replicas'] = 3
            for key in ('replicas', 'updatedReplicas', 'readyReplicas', 'availableReplicas'):
                doc['status'][key] = 3
        self.image = release.images.REPO + ':data06-sha-abcdef0@sha256:' + 'a'*64
        self.pods = [dict(metadata={'name': f'rc-{i}'},
                          spec={'containers': [dict(name='redis-consumer', image=self.image)]},
                          status=dict(phase='Running', podIP=f'10.1.0.{i}',
                                      conditions=[dict(type='Ready', status='True')])) for i in range(1, 4)]
        self.state = self.args['probe']
        self.state.update(positions={'0': 7, '1': 12, '2': 3, '3': 9}, code='same', policy_code='policy')
        self.state['owners'] = {'10.1.0.1': ['0', '3'], '10.1.0.2': ['1'], '10.1.0.3': ['2']}

    def read(self, drift=False, expected_image=None):
        client = Mock(HERE=ARGO)
        client.get.return_value = {'items': self.pods}
        member = {k: self.state[k] for k in ('env', 'run', 'code', 'policy_code')}
        client.kube.side_effect = [json.dumps(self.state), json.dumps(member),
                                   json.dumps(dict(member, run='wrong') if drift else member)]
        result = policy_checks.stream_state(client, 'redis-consumer', 'redis-consumer', 'redis-consumer',
                                            expected_image=expected_image)
        self.assertEqual([c.args[2] for c in client.kube.call_args_list], ['pod/rc-1', 'pod/rc-2', 'pod/rc-3'])
        return result

    def test_promoted_code_pair(self):
        for key, file in [('code', 'redis_kafka.py'), ('policy_code', 'replay_policy.py')]:
            self.state[key] = runtime_code.digest((release.ROOT/'data-pipeline/data06'/file).read_bytes())
        self.assertEqual(self.read(), self.read(expected_image=self.image))
        for key in ('code', 'policy_code'):
            with patch.dict(self.state, {key: 'wrong'}), self.assertRaisesRegex(ValueError, 'runtime code'):
                self.read(expected_image=self.image)
        with self.assertRaisesRegex(ValueError, 'image'):
            self.read(expected_image=self.image.replace('abcdef0', 'fedcba0'))

    def test_redis_ignores_only_confirmed_evictions(self):
        old = dict(metadata={'name': 'evicted'}, status=dict(phase='Failed', reason='Evicted'))
        self.pods.insert(0, old)
        self.assertTrue(self.read()['group_verified'])
        for phase, reason in [('Failed', 'Error'), ('Pending', 'Evicted'), ('Unknown', '')]:
            old['status'].update(phase=phase, reason=reason)
            with self.subTest(phase=phase), self.assertRaisesRegex(ValueError, 'Redis pod count'):
                self.read()
        old['status'].update(phase='Failed', reason='Evicted')
        self.pods.pop()
        with self.assertRaisesRegex(ValueError, 'Redis pod count'):
            self.read()

    def test_redis_only_three_ready_writers(self):
        self.args['probe'] = self.read()
        guard.check(**self.args)
        for n in (1, 2, 4):
            test = deepcopy(self.args)
            test['desired']['spec']['replicas'] = n
            with self.assertRaises(ValueError):
                guard.check(**test)
        for field in ('readyReplicas', 'updatedReplicas', 'availableReplicas', 'replicas'):
            test = deepcopy(self.args)
            test['live']['status'][field] = 2
            with self.assertRaises(ValueError):
                guard.check(**test)
        for name in ('spark', 'delta', 'spark-nov-full', 'feedback-bronze-1216'):
            self.assertEqual(guard.writers(name), 1)
        self.assertFalse(guard.stable('delta', self.args['live']))

    def test_admission_and_recovery_preserve_offsets(self):
        app = 'redis-consumer'
        state = self.read()
        client = Mock()
        client.get.return_value = self.args['live']
        with patch.object(policy_checks, 'stream_state', return_value=state), patch.object(
                policy_checks, 'probe', return_value=dict(batches_committed=True, caught_up=True)):
            facts = policy_checks.streaming(client, app)
            facts.update(quality_ok=True, replay_idle=True)
            rule = policy_checks.policy.STREAM
            self.assertEqual(policy_checks.policy.decide(rule, facts)['decision'], 'ALLOW')
            facts['caught_up'] = False
            self.assertEqual(policy_checks.policy.decide(rule, facts)['decision'], 'WAIT')
            client.get.return_value['status']['readyReplicas'] = 2
            facts.update(policy_checks.streaming(client, app))
            self.assertEqual(policy_checks.policy.decide(rule, facts)['decision'], 'BLOCK')
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                (folder / (app + '.baseline')).write_text(json.dumps(state))
                rollout.stream_proof(app, folder)
                state['positions']['1'] += 1
                with self.assertRaisesRegex(RuntimeError, 'progressed'):
                    rollout.stream_proof(app, folder)

    def test_reassignment_preserves_group_offsets(self):
        before = self.read()
        owners = self.state['owners']
        owners['10.1.0.1'], owners['10.1.0.2'] = owners['10.1.0.2'], owners['10.1.0.1']
        self.args.update(phase='after', before=before, probe=self.read())
        guard.check(**self.args)
        self.args['probe']['positions']['3'] -= 1
        with self.assertRaisesRegex(ValueError, 'regressed'):
            guard.check(**self.args)

    def test_missing_duplicate_or_foreign_assignment(self):
        for bad in ([], ['1'], ['0'], ['3', '0', '4']):
            with patch.dict(self.state['owners'], {'10.1.0.1': bad}), self.assertRaises(ValueError):
                self.read()
        self.pods[0]['status']['podIP'] = '10.1.1.1'
        with self.assertRaises(ValueError):
            self.read()

    def node_owners(self):
        for i, pod in enumerate(self.pods, 1):
            pod['status']['hostIP'] = f'192.0.2.{i}'
        # Reproduce the observed 2+2+2 assignment using documentation addresses.
        self.state['positions'] = {str(i): i + 1 for i in range(6)}
        self.state['owners'] = {'192.0.2.3': ['2', '5'], '192.0.2.1': ['0', '3'], '192.0.2.2': ['1', '4']}

    def test_redis_node_addresses_verify_all_six_partitions(self):
        self.node_owners()
        result = self.read()
        self.assertTrue(result['group_verified'])
        self.assertEqual(result['positions'], self.state['positions'])
        self.assertNotIn('owners', result)

    def test_redis_each_address_can_identify_one_pod(self):
        self.node_owners()
        owners = self.state['owners']
        owners[self.pods[0]['status']['podIP']] = owners.pop('192.0.2.1')
        self.assertTrue(self.read()['group_verified'])

    def test_redis_shared_node_needs_distinct_pod_addresses(self):
        self.node_owners()
        self.pods[1]['status']['hostIP'] = '192.0.2.1'
        owners = self.state['owners']
        owners[self.pods[1]['status']['podIP']] = owners.pop('192.0.2.2')
        with self.assertRaises(ValueError):
            self.read()
        owners[self.pods[0]['status']['podIP']] = owners.pop('192.0.2.1')
        self.assertTrue(self.read()['group_verified'])

    def test_redis_cannot_count_one_pod_twice(self):
        self.node_owners()
        owners = self.state['owners']
        owners[self.pods[0]['status']['podIP']] = owners.pop('192.0.2.2')
        with self.assertRaises(ValueError):
            self.read()

    def test_redis_node_match_rejects_unrelated_address(self):
        self.node_owners()
        with patch.dict(self.pods[1]['status'], hostIP='192.0.2.99'), self.assertRaises(ValueError):
            self.read()

    def test_redis_node_match_still_checks_assignments(self):
        self.node_owners()
        for bad in ([], ['0'], ['1', '5'], ['2', '5', '6']):
            with patch.dict(self.state['owners'], {'192.0.2.3': bad}), self.assertRaises(ValueError):
                self.read()

    def test_redis_node_match_requires_three_distinct_pod_ips(self):
        self.node_owners()
        for bad in ('', self.pods[1]['status']['podIP']):
            with patch.dict(self.pods[0]['status'], podIP=bad), self.assertRaises(ValueError):
                self.read()

    def test_unsafe_members(self):
        with self.assertRaisesRegex(ValueError, 'drift'):
            self.read(drift=True)
        with patch.dict(self.pods[0]['metadata'], deletionTimestamp='now'), self.assertRaises(ValueError):
            self.read()
        with patch.dict(self.pods[0]['status'], phase='Pending'), self.assertRaises(ValueError):
            self.read()
        self.pods[1]['spec']['containers'][0]['volumeMounts'] = [{'mountPath': '/opt/data06/redis_kafka.py'}]
        with self.assertRaisesRegex(ValueError, 'shadowed'):
            self.read()

    def test_broker_state_and_subscription(self):
        admin = Mock()
        info = {'g': Mock()}
        admin.AdminClient.return_value.describe_consumer_groups.return_value = info
        group = info['g'].result.return_value
        group.group_id = 'g'
        group.state.name = 'STABLE'
        member = Mock(host='/10.1.0.1')
        member.assignment.topic_partitions = [Mock(topic='events', partition=0)]
        group.members = [member]
        with patch.dict(sys.modules, {'confluent_kafka.admin': admin}), patch.object(
                probe, 'os', Mock(environ={'KAFKA_BOOTSTRAP_SERVERS': 'offline.invalid'})):
            self.assertEqual(probe.assignments('g', 'events'), {'10.1.0.1': ['0']})
            with self.assertRaises(ValueError):
                probe.assignments('g', 'other')
            group.state.name = 'PREPARING_REBALANCING'
            with self.assertRaises(ValueError):
                probe.assignments('g', 'events')

    def test_group_override_and_offset_rewind_blocked(self):
        self.args['probe'] = self.read()
        before = deepcopy(self.args['probe'])
        self.args['probe']['positions']['0'] -= 1
        with self.assertRaisesRegex(ValueError, 'regressed'):
            guard.check(**self.args, before=before)
        self.args['probe'] = self.read()
        for doc in (self.args['desired'], self.args['live']):
            doc['spec']['template']['spec']['containers'][0]['env'].append(
                dict(name='DATA06_REDIS_GROUP_ID', value='trial'))
        self.args['probe']['env']['DATA06_REDIS_GROUP_ID'] = probe.fingerprint('trial')
        with self.assertRaisesRegex(ValueError, 'group override'):
            guard.check(**self.args)

    def test_helper_and_env_source_are_scoped(self):
        self.args['probe'] = self.read()
        for doc in (self.args['desired'], self.args['live']):
            pod = doc['spec']['template']['spec']
            pod['containers'][0]['envFrom'] = [{'configMapRef': {'name': 'redis-consumer-run'}}]
            pod['initContainers'] = [dict(name='provide-prometheus-client', image='helper',
                                          volumeMounts=[dict(name='metrics-library', mountPath='/shared')])]
        guard.check(**self.args)
        with patch.dict(self.args['maps']['redis-consumer-run']['data'], DATA06_REDIS_GROUP_ID='other'):
            with self.assertRaises(ValueError):
                guard.check(**self.args)
        pod['initContainers'][0]['image'] = 'replacement'
        with self.assertRaises(ValueError):
            guard.check(**self.args)
        images = {'redis-consumer': 'new', 'provide-prometheus-client': 'helper'}
        rollout.policy_images('redis-consumer', images, 'new', images)
        import success
        state = {'redis-consumer': images, 'redis-recovery-watcher': {'watcher': 'new'}}
        self.assertEqual(success.observed('redis-consumer', state), 'new')
        state['redis-recovery-watcher']['watcher'] = 'stale'
        with self.assertRaises(ValueError):
            success.observed('redis-consumer', state)
        with self.assertRaises(RuntimeError):
            rollout.policy_images('redis-consumer', images, 'new', dict(images, **{'provide-prometheus-client': 'other'}))


# In the simulated SSH session even PATH is empty. All inputs are local fixtures.
REMOTE = r"""
send() { IFS= read -r x < "$1" || exit 90; printf '%s\n' "$x"; }
kubectl() {
    case "$4" in
        deployment) send live ;;
        configmap) send maps ;;
        jobs) send jobs ;;
        *) exit 91 ;;
    esac
}
timeout() {
    [ "$5" = exec ] || exit 92
    if [ -f patched ] && [ "$TEST_FAIL" = drift ]; then send old; else send probe; fi
}
argocd() {
    echo "$2" >> calls
    case "$2" in
        get) if [ -f synced ]; then send after; else send before; fi ;;
        manifests) if [ -f patched ]; then send next; else send live; fi ;;
        patch) echo ok > patched ;;
        sync)
            case "$*" in
                *"--resource apps:Deployment:spark-decision "*) ;;
                *) exit 93 ;;
            esac
            send next > live
            echo done > synced ;;
        wait) [ -f synced ] ;;
        *) exit 94 ;;
    esac
}
"""


class Script(unittest.TestCase):
    def simulate(self, failure):
        shell = str(Path(os.environ['ProgramFiles']) / 'Git/bin/bash.exe') if os.name == 'nt' else shutil.which('sh')
        sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=release.ROOT, text=True).strip()
        name = 'spark-nov-full'
        candidate = receipt('spark-decision', sha=sha)
        app = application(name, sha)
        plan = release.preview(release.build_plan(candidate, feedback=False, profile=name, streams=True))
        item = plan['applications'][name]
        args = context('spark')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def write(filename, value):
                (root / filename).write_bytes((json.dumps(value) + '\n').encode())

            write('candidate.json', candidate)
            write('before', app)
            app['spec']['source']['kustomize'] = {'patches': item['patches']}
            write('after', app)
            write('live', args['live'])
            new = args['desired']
            c = new['spec']['template']['spec']['containers'][0]
            c['image'] = item['images'][name]
            next(e for e in c['env'] if e['name'] == 'SPARK_IMAGE')['value'] = c['image']
            write('next', new)
            write('maps', {'items': [dict(metadata=dict(name=k), **v) for k, v in args['maps'].items()]})
            write('jobs', {'items': []})
            write('probe', args['probe'])
            write('old', dict(args['probe'], positions={'0': 1}))
            result = subprocess.run(
                [shell, '-c', existing.STUB, (ARGO / 'deploy-image.sh').as_posix(), '--release', 'candidate.json'],
                cwd=root, env=dict(os.environ, TEST_PYTHON=Path(sys.executable).as_posix(),
                                   TEST_SHELL=Path(shell).as_posix(), TEST_REMOTE=REMOTE, TEST_FAIL=failure,
                                   CD_APPLY_ENABLED='true', CD_STREAM_ENABLED='true', CD_SPARK_PROFILE=name,
                                   CD_STREAM_RUN_ID='bad' if failure == 'run' else 'RUN_ID',
                                   ARGO_SSH_USER='fixture', ARGO_SSH_KEY='unused', ARGO_SSH_HOST_KEYS='unused'),
                capture_output=True, text=True, timeout=90)
            return result, (root / 'calls').read_text().splitlines()

    def test_scoped_sync_and_two_preconditions(self):
        result, calls = self.simulate('')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ['get', 'manifests', 'patch', 'manifests', 'sync', 'wait', 'manifests', 'get'])
        result, calls = self.simulate('run')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('wrong run ID', result.stderr)
        self.assertNotIn('patch', calls)
        result, calls = self.simulate('drift')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('regressed', result.stderr)
        self.assertNotIn('sync', calls)
