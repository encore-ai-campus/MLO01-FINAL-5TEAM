"""No network, credentials or live inputs. Use actual release plans with local observations."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

from test_release import ARGO, SHA, application, receipt, release
import activity_probe as probe
import deployment_policy as policy
import policy_checks as checks
import rollout as cd
import release_lock


def plan(*jobs, **options):
    return release.build_plan(receipt(*jobs, feedback=True), feedback=True, **options)


def clear(plan):
    selected, _ = policy.targets(plan)
    locks = {'lock/' + scope: policy.lock_rule((scope,)) for scope in release_lock.scopes_for(selected)}
    return {name: dict.fromkeys(rule.required + rule.wait_for, True)
            for name, rule in {**selected, **locks}.items()}


class Decisions(unittest.TestCase):
    def test_complete_coverage_and_strict_evidence(self):
        required = set(release.ORDER) | {'airflow-worker-release', 'spark-decision', 'spark-delta'}
        self.assertEqual(set(policy.RULES), required)
        for app, rule in policy.RULES.items():
            facts = dict.fromkeys(rule.required + rule.wait_for, True)
            self.assertEqual(policy.decide(rule, facts)['decision'], 'ALLOW')
            for key in facts:
                with self.subTest(app=app, key=key):
                    expected = 'WAIT' if key in rule.wait_for else 'BLOCK'
                    self.assertEqual(policy.decide(rule, dict(facts, **{key: False}))['decision'], expected)
                    for unknown in (None, 'true', 1, [], {}):
                        self.assertEqual(policy.decide(rule, dict(facts, **{key: unknown}))['decision'], 'BLOCK')
                    missing = facts.copy()
                    missing.pop(key)
                    self.assertEqual(policy.decide(rule, missing)['reasons'], ['unknown:' + key])

    def test_mixed_candidate_does_not_split_or_promote(self):
        batch = plan('frontend', 'backend', 'spark', 'ml', streams=True)
        facts = clear(batch)
        facts['spark']['caught_up'] = False
        facts['lock/redis']['redis_idle'] = False
        facts['lock/airflow']['training_idle'] = False
        result = policy.evaluate(batch, facts)
        self.assertEqual(result['decision'], 'WAIT')
        for service in ('frontend', 'backend', 'delta'):
            self.assertEqual(result['services'][service]['decision'], 'ALLOW')
        for service in ('lock/redis', 'spark', 'lock/airflow'):
            self.assertEqual(result['services'][service]['decision'], 'WAIT')
        facts['spark']['matching_run'] = False
        result = policy.evaluate(batch, facts)
        self.assertEqual(result['decision'], 'BLOCK')
        self.assertEqual(result['services']['spark']['reasons'], ['unsafe:matching_run', 'pending:caught_up'])

    def test_config_changes_and_manual_services(self):
        candidate = dict(schema=1, commit=SHA, images={}, manifests=[
            'frontend', 'monitoring', 'jenkins', 'onprem', 'argocd', 'spark-operator',
            'discord-notifier', 'airflow-task-release', 'delta'])
        batch = release.build_plan(candidate, feedback=True, streams=True)
        evidence = clear(batch)
        result = policy.evaluate(batch, evidence)
        self.assertEqual(result['decision'], 'ALLOW')
        for name in candidate['manifests'][1:]:
            self.assertEqual(result['services'][name]['decision'], 'BLOCK')
        evidence['frontend']['rolling_safe'] = False
        self.assertEqual(policy.evaluate(batch, evidence)['decision'], 'BLOCK')
        batch['applications'].pop('frontend')
        with patch.object(checks, 'observe') as observe:
            self.assertEqual(checks.enforce(Mock(), batch), 'SKIP')
            observe.assert_not_called()

    def test_manual_only_and_profile_cannot_be_promoted(self):
        batch = plan('spark', 'spark-decision', streams=True, profile='spark-nov-full')
        result = policy.evaluate(batch, clear(batch))
        self.assertEqual(result['services']['spark']['reasons'], ['inactive-profile'])
        self.assertEqual(result['services']['spark-nov-full']['decision'], 'ALLOW')
        for name in ('spark', 'other', 'jenkins'):
            with self.assertRaises(ValueError):
                policy.targets({'applications': {name: {'action': 'sync', 'images': {}}}})

    def test_web_releases_do_not_wait_for_training_or_replay(self):
        batch = plan('frontend', 'backend')
        facts = clear(batch)
        facts['lock/airflow'] = {'training_idle': False}
        facts['lock/pipeline'] = {'pipeline_idle': False}
        report = policy.evaluate(batch, facts)
        self.assertEqual(report['decision'], 'ALLOW')
        self.assertEqual(set(report['services']), set(facts) - {'lock/airflow', 'lock/pipeline'})
        facts['lock/redis']['redis_idle'] = False
        self.assertEqual(policy.evaluate(batch, facts)['decision'], 'WAIT')
        dependent = plan('frontend', 'ml')
        evidence = clear(dependent)
        evidence['lock/airflow']['training_idle'] = False
        self.assertEqual(policy.evaluate(dependent, evidence)['decision'], 'WAIT')

    def test_patch_checks_only_requested_slots_and_configmap_identity(self):
        data = dict.fromkeys(release_lock.SLOTS, '')
        data.update(owner=release_lock.SCHEMA, airflow='other')
        cm = dict(data=data, metadata={'uid': 'id'})
        scopes = release_lock.scopes_for(('frontend', 'cart-worker'))
        patch = release_lock.change_owners(cm, scopes, '', 'candidate')
        expected = ['/data/' + key for key in scopes]
        self.assertEqual([entry['path'] for entry in patch if entry['op'] == 'replace'], expected)
        self.assertEqual([entry['path'] for entry in patch if entry['op'] == 'test'],
                         ['/metadata/uid', '/data/owner', *expected])
        self.assertFalse(any(cm['data'][key] for key in scopes))
        with self.assertRaisesRegex(release_lock.Busy, 'airflow'):
            release_lock.change_owners(cm, ('frontend', 'airflow'), '', 'candidate')
        self.assertEqual(cm['data']['frontend'], '')
        for owner in ('', 'legacy-deployer'):
            with self.assertRaisesRegex(RuntimeError, 'incompatible'):
                release_lock.change_owners(dict(cm, data=dict(data, owner=owner)), scopes, '', 'candidate')

    def test_suspended_operator_needs_approval(self):
        batch = plan('spark', profile='operator', streams=True)
        facts = clear(batch)
        self.assertEqual(policy.evaluate(batch, facts)['decision'], 'ALLOW')
        for name in ('spark-delta', 'spark-decision'):
            self.assertIn(name, batch['suspended_operator'])
            facts[name]['approved'] = False
            self.assertEqual(policy.evaluate(batch, facts)['decision'], 'BLOCK')

    def test_missing_tasks_and_held_profiles_never_activate(self):
        self.assertEqual(policy.evaluate(plan('spark'), {})['decision'], 'SKIP')
        batch = plan('day-close', 'airflow-task', 'redis-consumer', 'ml')
        facts = clear(batch)
        for name in ('replay', 'day-close', 'airflow-task-release', 'airflow-worker-release'):
            self.assertEqual(policy.evaluate(batch, facts)['services'][name]['mode'], 'next-run')


class AirflowRuntime(unittest.TestCase):
    def setUp(self):
        self.data = dict(REPLAY_RUN_ID='fixture-1', REPLAY_FIRST_CUTOFF_UTC='2019-10-01T00:00:00Z',
                         REPLAY_INTERVAL_HOURS='6', ML_REQUIRE_CUTOFF_MANIFESTS='1',
                         MLFLOW_EXPERIMENT_ID='fixture-private')
        self.config = {checks.OUTPUT: '/opt/airflow/shared/retraining', checks.COMMIT: SHA}
        self.environ = {key: {**self.config, **self.data} for key in ('scheduler', 'dag-processor')}
        self.api = Mock()
        self.api.kube.side_effect = self.kube
        self.active = False
        self.enterContext(patch.object(checks, 'lock_activity', side_effect=self.activity))
        self.enterContext(patch.object(checks, 'probe', side_effect=self.probe))

    def activity(self, api, scope):
        return dict.fromkeys(release_lock.activity_fields((scope,)), True)

    def probe(self, api, name, *args):
        return dict(dags_idle=not self.active) if name == 'airflow' else dict(replay_idle=True, quality_ok=True)

    def kube(self, *args, **kwargs):
        if args[0] == 'get':
            self.assertEqual(args[1], 'configmap')
            self.assertIn(args[2], ('airflow-config', 'airflow-training'))
            data = self.config if args[2] == 'airflow-config' else self.data
            for key in (*checks.RUNTIME, checks.OUTPUT, checks.COMMIT):
                self.assertIn('"' + key + '"', args[-1])
            return ''.join(json.dumps(k) + ':' + json.dumps(v) + ',' for k, v in data.items())
        self.assertEqual(args[:4], ('exec', '-i', 'deployment/airflow', '-c'))
        # Run the probe only in a local interpreter with synthetic values.
        env = {k: os.environ[k] for k in ('SYSTEMROOT', 'SystemRoot') if k in os.environ}
        return subprocess.check_output([sys.executable, '-I', '-B', '-', *args[9:]],
                                       input=kwargs['body'], env={**env, **self.environ[args[4]]}, text=True)

    def test_scope_and_recheck(self):
        batch = plan('airflow', 'airflow-task', 'ml')
        self.assertEqual(checks.enforce(self.api, batch), 'ALLOW')
        self.assertEqual(self.api.kube.call_count, 4)
        self.active = True
        with self.assertRaises(checks.Deferred):
            checks.enforce(self.api, batch)
        self.active = False
        self.environ['dag-processor']['REPLAY_RUN_ID'] = 'changed'
        with self.assertRaisesRegex(RuntimeError, 'blocked'):
            checks.enforce(self.api, batch, app='airflow')
        self.assertIn('unsafe:env_current', str(self.api.audit.call_args_list))
        self.assertNotIn('fixture-private', str(self.api.audit.call_args_list))

    def test_runtime_invalid(self):
        for name, value in (('REPLAY_RUN_ID', 'BAD'), ('REPLAY_FIRST_CUTOFF_UTC', '2019-10-01'),
                            ('REPLAY_INTERVAL_HOURS', '5'), ('ML_REQUIRE_CUTOFF_MANIFESTS', '0'),
                            ('MLFLOW_EXPERIMENT_ID', '  '), (checks.OUTPUT, 'override'), (checks.COMMIT, SHA)):
            self.assertFalse(checks.runtime_valid({**self.data, name: value}))
        for path, digest in checks.INPUTS:
            for invalid in ({path: 'file'}, {digest: 'a'*64}, {path: '', digest: ''}, {path: 'file', digest: 'x'}):
                self.assertFalse(checks.runtime_valid({**self.data, **invalid}))
            self.assertTrue(checks.runtime_valid({**self.data, path: 'file', digest: 'a'*64}))

    def test_materials_rechecked_without_exposing_inputs(self):
        path = '/opt/airflow/shared/retraining/private-fixture/list.json'
        self.data.update(REPLAY_FIRST_CUTOFF_UTC='2019-11-27T00:00:00Z', ML_REPLAY_MATERIALS_PATH=path,
                         ML_REPLAY_MATERIALS_SHA256_PATH=path + '.sha256')
        for env in self.environ.values():
            env.update(self.data)
        self.assertEqual(checks.enforce(self.api, plan('ml')), 'ALLOW')
        self.environ['scheduler']['ML_REPLAY_MATERIALS_SHA256_PATH'] = path + '.old'
        with self.assertRaisesRegex(RuntimeError, 'blocked'):
            checks.enforce(self.api, plan('ml'), app='airflow')
        self.assertIn('unsafe:env_current', str(self.api.audit.call_args_list))
        self.assertNotIn('private-fixture', str(self.api.audit.call_args_list))

    def test_materials_contract(self):
        path = '/opt/airflow/shared/retraining/inputs.json'
        fixed = dict(self.data, REPLAY_FIRST_CUTOFF_UTC='2019-11-27T00:00:00Z',
                     ML_REPLAY_MATERIALS_PATH=path, ML_REPLAY_MATERIALS_SHA256='a'*64)
        self.assertTrue(checks.runtime_valid(fixed))
        for update in (dict(ML_REPLAY_MATERIALS_SHA256_PATH=path + '.sha256'),
                       dict(ML_REPLAY_MATERIALS_SHA256='F'*64), dict(ML_REPLAY_MATERIALS_PATH=''),
                       dict(ML_REPLAY_MATERIALS_PATH='/tmp/outside'), dict(REPLAY_INTERVAL_HOURS='12'),
                       dict(REPLAY_FIRST_CUTOFF_UTC=self.data['REPLAY_FIRST_CUTOFF_UTC'])):
            with self.subTest(fields=list(update)):
                self.assertFalse(checks.runtime_valid({**fixed, **update}))
        for key in ('ML_REPLAY_MATERIALS_PATH', 'ML_REPLAY_MATERIALS_SHA256_PATH', 'ML_REPLAY_MATERIALS_SHA256'):
            self.assertIn(key, checks.RUNTIME)
            self.assertFalse(checks.runtime_valid({**self.data, key: ''}))
            with patch.dict(self.config, {key: 'override'}):
                self.assertFalse(checks.airflow_runtime(self.api)['runtime_ok'])

    def test_missing_or_stale(self):
        for batch in (plan('ml'), plan('airflow-task'), dict(commit=SHA, applications={
                'airflow': dict(action='sync', images={}, dags={'fixture': 'a'*64})})):
            with patch.dict(self.config, {checks.OUTPUT: '/opt/airflow/shared/retraining/retries/old'}), \
                    self.assertRaisesRegex(RuntimeError, 'blocked'):
                checks.enforce(self.api, batch)
            with patch.dict(self.data, REPLAY_RUN_ID=''), self.assertRaisesRegex(RuntimeError, 'blocked'):
                checks.enforce(self.api, batch)
        self.api.kube.side_effect = RuntimeError('fixture-private')
        with self.assertRaisesRegex(RuntimeError, 'blocked'):
            checks.enforce(self.api, plan('ml'))
        self.assertIn('unknown:runtime_ok', str(self.api.audit.call_args_list))
        self.assertNotIn('fixture-private', str(self.api.audit.call_args_list))

    def test_unrelated(self):
        with patch.object(checks, 'airflow_runtime') as read:
            checks.observe(self.api, plan('day-close'), {'day-close': policy.RULES['day-close']})
            read.assert_not_called()


class Observations(unittest.TestCase):
    def test_replay_clock_and_quality(self):
        client = Mock()
        client.hvals.return_value = []
        for state in ('replaying', 'operator_paused', 'waiting_daily_batch', 'no_replay'):
            client.hgetall.return_value = dict(status=state, last_run_id='r',
                                              replay_run_id='' if state == 'no_replay' else 'r')
            self.assertEqual(probe.clock(client)['replay_idle'], state == 'no_replay')
        client.hvals.return_value = ['{"blocked":{"attempt":2}}']
        self.assertFalse(probe.clock(client)['quality_ok'])
        client.hgetall.return_value['status'] = 'unknown'
        with self.assertRaises(ValueError):
            probe.clock(client)

    def test_active_jobs_failed_reads_and_training(self):
        api = Mock()
        job = dict(metadata={'name': 'event-replay-a'}, spec={'template': {'spec': {'containers': []}}})
        for scope, prefix in (('pipeline', 'event-replay'), ('pipeline', 'day-close'),
                              ('redis', 'redis-db0'), ('redis', 'redis-recovery')):
            job['metadata']['name'] = prefix + '-a'
            api.get.return_value = {'items': [job]}
            for candidate in ('pipeline', 'redis'):
                self.assertEqual(checks.lock_activity(api, candidate)[candidate + '_idle'], candidate != scope)
        api.kube.assert_not_called()
        api.HERE = ARGO
        api.get.return_value = {'items': [{'status': {'phase': 'Pending'}}]}
        for status, expected in [('BUSY', False), ('IDLE', True), ('unknown', None)]:
            api.kube.return_value = status
            facts = checks.lock_activity(api, 'airflow')
            self.assertFalse(facts['tasks_idle'])
            self.assertIs(facts['training_idle'], expected)

    def test_request_processing_and_missing_partitions(self):
        prefix = 'rec_conversion_request_'
        text = '\n'.join(prefix + key + '{partition="0"} ' + str(value)
                         for key, value in [('lag_available', 1), ('lag', 0), ('buffered', 0)])
        text += '\n' + prefix + 'in_flight 0'
        self.assertTrue(all(probe.conversion(text).values()))
        self.assertFalse(probe.conversion(text.replace('in_flight 0', 'in_flight 1'))['requests_idle'])
        self.assertFalse(probe.conversion(text.replace('lag{partition="0"} 0', 'lag{partition="0"} 3'))
                         ['published_and_committed'])
        for bad in ('', text + '\n' + text, text.replace('buffered{partition="0"', 'buffered{partition="1"')):
            with self.assertRaises(ValueError):
                probe.conversion(bad)

    def test_spark_completed_vs_in_flight(self):
        for latest, expected in ((1, True), (2, False)):
            source = 'v1\n{}\n{"actions":{"0":14}}\n'
            with patch.object(probe.subprocess, 'run', side_effect=[
                    Mock(stdout=source), Mock(stdout=f'/offsets/{latest}\n')]):
                self.assertEqual(probe.spark_offsets('s3a://test/folder', 1),
                                 (expected, {'actions': {'0': 14}}))

    def test_no_offset_commit_and_missing_partitions(self):
        client = Mock()
        meta = Mock(error=None, partitions={0: None, 1: None})
        client.list_topics.return_value.topics = {'input': meta}
        client.get_watermark_offsets.return_value = (3, 11)
        with patch.dict(sys.modules, confluent_kafka=Mock()):
            for last, expected in [(11, True), (10, False)]:
                self.assertEqual(probe.caught_up(client, ['input'], {'input': {'0': 11, '1': last}}), expected)
            for invalid in ({}, {'0': 11}, {'0': 1, '1': 11}, {'0': 12, '1': 11}):
                with self.assertRaises(ValueError):
                    probe.caught_up(client, ['input'], {'input': invalid})
        client.commit.assert_not_called()
        client.subscribe.assert_not_called()

    def test_capacity_requires_one_schedulable_node(self):
        node = dict(metadata={'name': 'one'}, spec={}, status=dict(
            allocatable={'cpu': '2', 'memory': '2Gi'}, conditions=[{'type': 'Ready', 'status': 'True'}]))
        pod = dict(containers=[dict(resources=dict(requests={'cpu': '1400m', 'memory': '1.6Gi'}))])
        allocations = 'one 100m,250m 128Mi,128Mi <none> <none> <none> <none>'
        self.assertTrue(checks.capacity([node], allocations, pod))
        self.assertFalse(checks.capacity([node], allocations.replace('250m', '600m'), pod))
        self.assertFalse(checks.capacity([node], allocations.replace('128Mi', '512Mi'), pod))
        node['spec']['unschedulable'] = True
        self.assertFalse(checks.capacity([node], allocations, pod))
        with self.assertRaises(ValueError):
            checks.capacity([node], '', pod)

    def test_tunnel_single_replica_requires_bound_window(self):
        now = datetime.now(timezone.utc)
        interval = dict(start=(now - timedelta(minutes=3)).isoformat(),
                        end=(now + timedelta(minutes=5)).isoformat(), commit=SHA)
        with patch.object(checks, 'rendered', return_value={'strategy': {'type': 'Recreate'}}), \
                patch.dict(os.environ, CD_TUNNEL_WINDOW=json.dumps(interval)):
            self.assertTrue(checks.tunnel_safe(Mock(), SHA))
            self.assertFalse(checks.tunnel_safe(Mock(), 'b'*40))
            self.assertEqual(policy.decide(policy.RULES['cloudflared'],
                                           dict(approved=False, tunnel_safe=True))['decision'], 'BLOCK')

    def test_approval_requires_matching_unexpired_plan(self):
        with patch.dict(os.environ, CD_DISCORD_APPROVAL_ENABLED='true', BUILD_NUMBER='19',
                        CD_DISCORD_PRIMARY_APPROVER_ID='12345678901234567', CD_DISCORD_APPROVER_IDS='',
                        CD_DISCORD_GUILD_ID='42', CD_DISCORD_CHANNEL_ID='43'), \
                patch.object(checks.discord_approval, 'load_request', return_value=({'commit': SHA}, {'commit': SHA})), \
                patch.object(Path, 'read_bytes') as read:
            for hours, expected in ((-1, False), (1, True), (6, False), (7, False)):
                read.return_value = json.dumps(dict(commit=SHA, build='19', decision='approve',
                    user_id=12345678901234567, guild_id=42, channel_id=43,
                    time=(datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat())).encode()
                self.assertEqual(checks.approved({'commit': SHA}), expected)
                self.assertFalse(checks.approved({'commit': 'c'*40}))


class WebConfig(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.enterContext(patch.object(checks, 'lock_activity', return_value={'redis_idle': True}))
        self.enterContext(patch.object(checks, 'capacity', return_value=True))

    def fixture(self, app):
        container = 'django' if app == 'frontend' else 'fastapi'
        deployment, hpa = [yaml.safe_load((release.K8S / app / file).read_bytes())
                           for file in ('deployment.yaml', 'hpa.yaml')]
        pod = deployment['spec']['template']['spec']
        target, = [c for c in pod['containers'] if c['name'] == container]
        cm = app + '-runtime-1234567890'
        settings = dict(line.split('=', 1) for line in yaml.safe_load(
            (release.K8S / app / 'kustomization.yaml').read_bytes())['configMapGenerator'][0]['literals'])
        for item in target['envFrom']:
            if 'configMapRef' in item:
                item['configMapRef']['name'] = cm
        for item in target['env']:
            ref = item.get('valueFrom', {}).get('configMapKeyRef')
            if ref:
                ref['name'] = cm
        self.docs = [deployment, hpa, dict(kind='ConfigMap', metadata={'name': cm}, data=settings)]
        self.current = dict(name=container, env=[])
        self.api.get.return_value = dict(spec={'template': {'spec': {'containers': [self.current]}}},
                                         status=dict(readyReplicas=2, availableReplicas=2))
        self.batch = dict(commit=SHA, applications={app: dict(action='sync', images={})})
        return target

    def check(self, app=None):
        self.api.remote.side_effect = [yaml.safe_dump_all(self.docs), '{"items":[]}', 'requests']
        return checks.enforce(self.api, self.batch, app=app)

    def test_live_literals_block_even_when_equal_and_never_log_values(self):
        for app, second in [('frontend', 'SCREEN_BEHAVIOR_SCOPE'), ('backend', 'REC_FALLBACK_LIVE_RUN_ID')]:
            with self.subTest(app=app):
                self.api.reset_mock()
                target = self.fixture(app)
                self.current['env'] = target['env'] + [
                    dict(name='REC_HOME_EXPLORATION_ENABLED', value='1'),
                    dict(name=second, value='private-fixture')]
                with self.assertRaisesRegex(RuntimeError, 'blocked'):
                    self.check()
                audit = self.api.audit.call_args_list
                event, = [c for c in audit if c.args == (app, 'config-env-conflict')]
                hits = event.kwargs['conflicts']
                self.assertEqual({h['variable'] for h in hits}, {'REC_HOME_EXPLORATION_ENABLED', second})
                self.assertTrue(all(h['origin'] == 'live' and h['via'] == 'envFrom'
                                    and h['container'] == target['name'] for h in hits))
                self.assertIn('unsafe:config_env_clear', str(audit))
                self.assertNotIn('private-fixture', str(audit))
                self.assertNotIn('nov-full-', str(audit))

    def test_config_proposal_rechecks_aliased_key_before_sync(self):
        target = self.fixture('backend')
        self.batch.update(kind='config-release', proposal='b' * 40)
        target['envFrom'] = []
        target['env'].append(dict(name='FLAG', valueFrom={'configMapKeyRef': {
            'name': self.docs[-1]['metadata']['name'], 'key': 'REC_HOME_EXPLORATION_ENABLED'}}))
        self.current['env'] = [dict(name='OTHER', value='literal')]
        self.assertEqual(self.check(), 'ALLOW')
        self.current['env'].append(dict(name='FLAG'))
        with self.assertRaisesRegex(RuntimeError, 'blocked'):
            self.check('backend')
        event, = [c for c in self.api.audit.call_args_list if c.args[1] == 'config-env-conflict']
        self.assertEqual(event.kwargs['revision'], self.batch['proposal'])
        self.assertEqual(event.kwargs['conflicts'][0]['via'], 'configMapKeyRef')
        self.assertEqual(self.api.remote.call_args_list[-3].args[-1], self.batch['proposal'])

    def test_missing_or_ambiguous_map_blocks_without_guessing_keys(self):
        for case in ('missing', 'foreign', 'duplicate'):
            with self.subTest(case=case):
                self.fixture('frontend')
                if case == 'missing':
                    self.docs.pop()
                elif case == 'foreign':
                    self.docs[-1]['metadata']['namespace'] = 'other'
                else:
                    self.docs.append(self.docs[-1])
                with self.assertRaisesRegex(RuntimeError, 'blocked'):
                    self.check()
                self.assertIn('unknown:config_env_clear', str(self.api.audit.call_args_list))

    def test_prefix_container_scope_and_rendered_override(self):
        source = dict(prefix='P_', configMapRef={'name': 'settings'})
        init = dict(name='init', envFrom=[source], env=[dict(name='P_FLAG', value='secret-fixture')])
        desired = dict(containers=[dict(name='web')], initContainers=[init])
        live = dict(containers=[dict(name='web', env=[dict(name='P_FLAG', value='1')])],
                    initContainers=[dict(name='init', env=[dict(name='FLAG'), dict(name='P_FLAG', value='')])])
        hits = checks.config_env_conflicts(desired, live, {'settings': {'FLAG'}})
        self.assertEqual([(h['origin'], h['container'], h['variable']) for h in hits],
                         [('live', 'init', 'P_FLAG'), ('rendered', 'init', 'P_FLAG')])
        self.assertNotIn('secret-fixture', str(hits))


class ReleaseGate(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(cd, 'REPORT', self.root / 'deployment.jsonl'))
        self.enterContext(patch.object(cd, 'remote', side_effect=AssertionError('SSH disabled')))
        self.enterContext(patch.dict(os.environ, CD_APPLY_ENABLED='true'))
        self.original_apply = cd.apply
        self.launch = self.enterContext(patch.object(cd, 'apply'))

    def test_preflight_without_writes_and_ledger_order(self):
        batch = plan('frontend')
        facts = clear(batch)
        with patch.object(cd.subprocess, 'check_output', return_value=json.dumps(batch)), \
                patch.object(cd, 'remote', side_effect=lambda *args: json.dumps(application(args[3]))) as read, \
                patch.object(checks, 'observe', return_value=facts):
            cd.main('candidate')
            self.assertEqual([c.args for c in read.call_args_list],
                             [('argocd', 'app', 'get', name, '-o', 'json') for name in batch['applications']])
            self.launch.assert_called_once()
            self.assertEqual(json.loads(cd.REPORT.read_text().splitlines()[0])['event'], 'candidate')
            facts['lock/redis']['redis_idle'] = False
            with self.assertRaises(checks.Deferred):
                cd.main('candidate')
            facts['frontend']['two_ready'] = False
            with self.assertRaisesRegex(RuntimeError, 'blocked'):
                cd.main('candidate')
        self.launch.assert_called_once()
        decisions = [json.loads(row) for row in cd.REPORT.read_text().splitlines()]
        self.assertEqual([row['decision'] for row in decisions if row['app'] == 'frontend'],
                         ['ALLOW', 'ALLOW', 'BLOCK'])
        self.assertEqual([row['decision'] for row in decisions if row['app'] == 'cart-worker'],
                         ['ALLOW', 'ALLOW', 'ALLOW'])
        self.assertFalse(any(row['event'] in ('started', 'verified') for row in decisions))

    def test_direct_recovery_uses_each_last_applied_revision(self):
        batch = plan('frontend', 'mlflow')
        obj = application('mlflow')
        obj['metadata']['uid'] = 'mlflow-fixture'
        old = 'c'*40
        obj['status']['history'] = [dict(source=obj['spec']['source'], revision=old)]

        def lookup(*args):
            return json.dumps(obj if args[3] == 'mlflow' else application(args[3]))

        with patch.object(cd.subprocess, 'check_output', return_value=json.dumps(batch)), \
                patch.object(cd, 'remote', side_effect=lookup), patch.object(checks, 'observe', return_value=clear(batch)), \
                patch.object(cd.configmap_recovery, 'preflight') as maps, \
                patch.dict(os.environ, CD_DISCORD_APPROVAL_ENABLED='true',
                           CD_RECOVERY_PAIRS=json.dumps({'mlflow': [SHA, 'd'*40]})):
            with self.assertRaisesRegex(RuntimeError, 'mlflow'):
                cd.main('candidate')
            maps.assert_not_called()
            self.launch.assert_not_called()
            os.environ['CD_RECOVERY_PAIRS'] = json.dumps({'mlflow': [SHA, old]})
            cd.main('candidate')
            self.launch.assert_called_once()
            work = self.root / 'source'
            work.mkdir()
            (work / 'stream-plan').write_text(json.dumps(batch))
            (work / 'mlflow.patch').write_text('[]')
            obj['status']['history'][-1]['revision'] = 'f'*40
            (work / 'mlflow.json').write_text(json.dumps(obj))
            with patch.object(cd, 'verify', return_value={}), self.assertRaisesRegex(RuntimeError, 'mlflow'):
                cd.hook(self.root, 'save', 'mlflow', work)
            self.assertFalse((self.root / 'mlflow.json').exists())

    def test_recovery_compatibility_is_exact_and_fails_closed(self):
        base = 'b'*40
        pair = json.dumps([SHA, base])
        for raw in ('not-json', 'null', '[]', '{"mlflow":"sensitive-value"}',
                    '{"mlflow":null,"mlflow":' + pair + '}',
                    json.dumps({'mlflow': [base, SHA]}), json.dumps({'mlflow': [SHA, base[:7]]})):
            with self.subTest(raw=raw), patch.dict(os.environ, CD_RECOVERY_PAIRS=raw):
                cd.require_recovery(cd.SAFE, SHA, base)
                with self.assertRaises(RuntimeError) as error:
                    cd.require_recovery(['frontend', 'mlflow'], SHA, base)
                self.assertNotIn('sensitive-value', str(error.exception))
                self.assertNotIn(SHA, str(error.exception))

    def test_dev_automation_stops_batch_before_pending_lock_or_drain(self):
        batch = plan('backend', 'conversion-worker')

        def snapshot(*args):
            name = args[3]
            obj = application(name)
            if name == 'backend':
                obj['spec']['syncPolicy'] = {'automated': {'enabled': True, 'prune': True}}
            return json.dumps(obj)
        with patch.dict(os.environ, CD_MANAGE_PENDING='true'), \
                patch.object(cd.subprocess, 'check_output', return_value=json.dumps(batch)), \
                patch.object(checks, 'observe', return_value=clear(batch)), \
                patch.object(cd, 'remote', side_effect=snapshot) as read, \
                patch('pending_cd.begin') as begin, patch.object(cd, 'swap') as lock, \
                self.assertRaisesRegex(RuntimeError, 'manual sync.*backend'):
            cd.main('candidate')
        self.assertEqual(read.call_args.args, ('argocd', 'app', 'get', 'backend', '-o', 'json'))
        self.assertIn('direct-preflight-blocked', cd.REPORT.read_text())
        begin.assert_not_called()
        lock.assert_not_called()
        self.launch.assert_not_called()

    def test_gitops_preflight_rejects_legacy_sources_without_refresh(self):
        import gitops_main
        for name in ('frontend', 'backend', 'airflow', 'cloudflared', 'feedback-bronze-1216'):
            obj = application(name)
            if name == 'backend':
                obj['spec']['syncPolicy'] = {'automated': {'enabled': True, 'prune': True}}
            with self.subTest(app=name), patch.object(cd, 'remote', return_value=json.dumps(obj)) as read:
                with self.assertRaisesRegex(RuntimeError, 'main source'):
                    gitops_main.check_app(cd, name, SHA)
                read.assert_called_once_with('argocd', 'app', 'get', name, '-o', 'json')
        with patch.dict(os.environ, CD_GITOPS_ENABLED='true'), \
                patch.object(cd, 'admission') as admission, self.assertRaisesRegex(RuntimeError, 'direct restore'):
            cd.restore('backend', {}, 'owner', self.root, SHA)
        admission.assert_not_called()

    def test_no_approval_from_candidate_and_no_credential_leak(self):
        batch = dict(commit=SHA, applications={'cloudflared': dict(action='sync', images={})},
                     approved=True, facts={'approved': True, 'tunnel_safe': True})
        with patch.object(checks, 'tunnel_safe', return_value=True), \
                patch.dict(os.environ, CD_DISCORD_APPROVAL_ENABLED='false'), \
                self.assertRaisesRegex(RuntimeError, 'blocked'):
            checks.enforce(cd, batch)
        self.assertIn('unsafe:approved', cd.REPORT.read_text())
        with patch.object(checks, 'lock_activity', side_effect=ValueError('confidential-value')), \
                self.assertRaisesRegex(RuntimeError, 'blocked'):
            checks.enforce(cd, plan('frontend'))
        self.assertIn('unknown:redis_idle', cd.REPORT.read_text())
        self.assertNotIn('confidential-value', cd.REPORT.read_text())

    def test_activity_after_admission_prevents_journal_write(self):
        batch = plan('conversion-worker')
        worker = 'conversion-request-worker'
        (self.root / 'stream-plan').write_text(json.dumps(batch))
        (self.root / (worker + '.json')).write_text('{}')
        facts = clear(batch)
        with patch.object(checks, 'observe', return_value=facts), patch.object(cd, 'admission'), \
                patch.object(cd.worker_drain, 'verify', side_effect=RuntimeError('worker resumed')), \
                self.assertRaisesRegex(RuntimeError, 'worker resumed'):
            cd.hook(self.root, 'start', worker, self.root)
        self.assertFalse((self.root / 'journal').exists())

    def test_linked_backend_waits_for_conversion_worker_gate(self):
        batch = plan('backend', 'conversion-worker')
        (self.root / 'stream-plan').write_text(json.dumps(batch), encoding='utf8')
        (self.root / 'backend.json').write_text('{}', encoding='utf8')
        with patch.object(cd, 'admission'), patch.object(checks, 'enforce'), \
                patch.object(cd.worker_drain, 'verify', side_effect=RuntimeError('worker restarted')) as drain, \
                self.assertRaisesRegex(RuntimeError, 'worker restarted'):
            cd.hook(self.root, 'start', 'backend', self.root)
        drain.assert_called_once_with(cd, self.root, 'conversion-request-worker')
        self.assertFalse((self.root / 'journal').exists())

    def test_activity_unavailable_never_allows_or_locks(self):
        batch = plan('mlflow')
        with patch.object(cd.subprocess, 'check_output', return_value=json.dumps(batch)), \
                patch.object(cd, 'swap') as lock, self.assertRaisesRegex(RuntimeError, 'blocked'):
            cd.main('candidate')
        lock.assert_not_called()
        self.launch.assert_not_called()

    def test_lock_contention_defers_without_writing(self):
        with patch.object(cd, 'swap', side_effect=release_lock.Busy('occupied scopes: frontend')) as lock, \
                patch.object(cd.subprocess, 'run') as shell, self.assertRaises(checks.Deferred):
            self.original_apply('candidate', self.root, SHA, plan('frontend'))
        lock.assert_called_once_with(('cart', 'frontend', 'redis'), '', self.root.name)
        shell.assert_not_called()
        self.assertIn('lock-busy', cd.REPORT.read_text())

    def test_operator_only_never_bypasses_lock(self):
        batch = plan('spark', profile='operator', streams=True)
        with patch.object(checks, 'observe', return_value={}), \
                patch.object(cd.subprocess, 'check_output', return_value=json.dumps(batch)), \
                self.assertRaisesRegex(RuntimeError, 'blocked'):
            cd.main('candidate')
        self.launch.assert_not_called()

    def test_lock_rechecks_activity_and_fails_closed(self):
        facts = {'tasks_idle': True, 'training_idle': True}
        with patch.object(checks, 'lock_activity', return_value=facts):
            checks.check_lock_activity(cd, ('airflow',))
            facts['training_idle'] = False
            with self.assertRaises(checks.Deferred):
                checks.check_lock_activity(cd, ('airflow',))
            facts['tasks_idle'] = None
            with self.assertRaisesRegex(RuntimeError, 'unknown'):
                checks.check_lock_activity(cd, ('airflow',))

    def test_operator_rechecks_each_approval_before_writing(self):
        batch = plan('spark', profile='operator', streams=True)
        apps = list(batch['suspended_operator'])
        facts = clear(batch)
        facts[apps[-1]]['approved'] = False
        with patch.object(cd, 'swap'), patch.object(cd, 'admission'), patch.object(cd.subprocess, 'run'), \
                patch.object(cd.operator_cd, 'baseline', return_value={}), \
                patch.object(cd.operator_cd, 'deploy') as deploy, \
                patch.object(checks, 'observe', return_value=facts) as read, \
                self.assertRaisesRegex(RuntimeError, 'blocked'):
            self.original_apply('candidate', self.root, SHA, batch)
        self.assertEqual([list(call.args[2]) for call in read.call_args_list], [[name] for name in apps])
        self.assertEqual([list(call.args[3]) for call in deploy.call_args_list], [[apps[0]]])

    def test_realistic_rolling_plan_and_cart_recheck(self):
        batch = plan('frontend')
        api = Mock(HERE=ARGO, CHECK=cd.CHECK)
        frontend = yaml.safe_load((release.K8S / 'frontend/deployment.yaml').read_bytes())
        api.get.side_effect = [{'items': []}, dict(frontend, status=dict(readyReplicas=2, availableReplicas=2)),
                               {'spec': {'replicas': 1, 'strategy': {'type': 'Recreate'}},
                                'status': {'replicas': 1}}]
        api.kube.side_effect = [json.dumps({'redis_ok': True, 'drain_supported': False})]
        node = dict(metadata={'name': 'one'}, spec={}, status=dict(
            allocatable={'cpu': '2', 'memory': '2Gi'}, conditions=[{'type': 'Ready', 'status': 'True'}]))
        api.remote.side_effect = ['\n---\n'.join((release.K8S / 'frontend' / f).read_text(encoding='utf8')
                                                for f in ('deployment.yaml', 'hpa.yaml')) +
                                  '\n---\nkind: ConfigMap\nmetadata: {name: frontend-runtime}\n'
                                  'data: {REC_HOME_EXPLORATION_ENABLED: "1", SCREEN_BEHAVIOR_SCOPE: auto}',
                                  json.dumps({'items': [node]}), 'one 250m 1Gi <none> <none> <none> <none>']
        with self.assertRaisesRegex(RuntimeError, 'blocked'):
            checks.enforce(api, batch)
        decisions = {c.args[0]: c.kwargs['decision'] for c in api.audit.call_args_list if c.args[1] == 'policy'}
        self.assertEqual(decisions, {'frontend': 'ALLOW', 'cart-worker': 'BLOCK',
                                     'lock/frontend': 'ALLOW', 'lock/cart': 'ALLOW', 'lock/redis': 'ALLOW'})
        self.assertEqual(api.get.call_args_list[0].args, ('jobs',))
        self.assertEqual(api.kube.call_count, 1)

    def test_jenkins_does_not_record_a_wait_as_success(self):
        script = (ARGO / 'Jenkinsfile').read_text(encoding='utf8')
        wait = script.index('status == 75')
        self.assertLess(script.index('rollout.py'), wait)
        self.assertIn("currentBuild.result = 'ABORTED'", script[wait:])
        self.assertLess(script.index('status != 0', wait), script.index('success.py cd'))
        self.assertLess(script.index('rolloutVerified = true', wait), script.index('success.py cd'))

    def test_recovery_waits_for_worker_to_finish(self):
        source = {'path': 'old'}
        record = {'source': source, 'target': source, 'uid': 'app-id',
                  'destination': {}, 'revision': SHA, 'state': {}}
        app = {'metadata': {'uid': 'app-id'},
               'spec': {'project': 'default', 'destination': {}, 'source': source},
               'status': {'history': [{'revision': SHA}]}}
        with patch.object(cd, 'admission'), patch.object(cd, 'remote', return_value=json.dumps(app)) as remote, \
                patch.object(cd.worker_drain, 'wait', side_effect=checks.Deferred('worker busy')), \
                self.assertRaises(checks.Deferred):
            cd.restore('cart-worker', record, 'owner', self.root, SHA)
        remote.assert_called_once_with('argocd', 'app', 'get', 'cart-worker', '--refresh', '-o', 'json')

    def test_wait_exit_before_and_after_first_write(self):
        import subprocess
        # Use the same scope both before and after writing the first journal record.
        batch = plan('frontend')
        with patch.object(cd, 'swap') as lock, patch.object(cd, 'admission'), \
                patch.object(cd.subprocess, 'run', side_effect=subprocess.CalledProcessError(75, 'fixture')), \
                patch.object(cd, 'restore') as restore:
            with self.assertRaises(checks.Deferred):
                self.original_apply('fixture', self.root, SHA, batch)
            restore.assert_not_called()
            (self.root / 'journal').write_text('frontend\n')
            (self.root / 'frontend.json').write_text('{}')
            with self.assertRaises(subprocess.CalledProcessError):
                self.original_apply('fixture', self.root, SHA, batch)
            restore.assert_called_once()
            self.assertEqual(lock.call_count, 4)
            with patch.object(cd, 'admission', side_effect=checks.Deferred('busy')), \
                    self.assertRaisesRegex(RuntimeError, 'after deployment started'):
                self.original_apply('fixture', self.root, SHA, batch)
            self.assertEqual(restore.call_count, 2)

    def test_feedback_stream_uses_its_own_identity(self):
        api = Mock()
        doc = {'spec': {'replicas': 1, 'strategy': {'type': 'Recreate'},
                        'template': {'spec': {'containers': [{'command': ['--kafka', 'fixture']}]}}},
               'metadata': {'generation': 2},
               'status': dict(replicas=1, updatedReplicas=1, readyReplicas=1,
                              availableReplicas=1, observedGeneration=2)}
        api.get.return_value = doc
        app = 'feedback-bronze-1216'
        for run in (app, 'wrong'):
            with patch.object(checks, 'probe', side_effect=[
                    dict(identity=['uri', 'query'], positions={'committed': 1}, run=run),
                    dict(batches_committed=True, caught_up=True)]):
                facts = checks.streaming(api, app)
                self.assertEqual(facts['matching_run'], run == app)

    def test_git_hpa_cannot_shrink_or_freeze_pods(self):
        api = Mock()
        deployment = (release.K8S / 'backend/deployment.yaml').read_text(encoding='utf8')
        hpa = (release.K8S / 'backend/hpa.yaml').read_text(encoding='utf8')
        for docs in (deployment, deployment + '\n---\n' + hpa.replace('minReplicas: 2', 'minReplicas: 1'),
                     deployment.replace('spec:', 'spec:\n  replicas: 2', 1) + '\n---\n' + hpa):
            api.remote.return_value = docs
            with self.assertRaises(ValueError):
                checks.rendered(api, 'backend', SHA)

    def test_mlflow_active_training(self):
        history = [json.dumps({'experiments': [{'experiment_id': '7'}]}), '{}', '{"runs":[{}]}']
        with patch.object(probe, 'request', side_effect=history):
            self.assertFalse(probe.tracking_idle())
        with patch.object(probe, 'request', return_value='{"experiments":[],"next_page_token":"next"}'), \
                self.assertRaises(ValueError):
            probe.tracking_idle()

    def test_clock_cannot_switch_between_reads(self):
        client = Mock()
        client.hgetall.side_effect = [dict(status='no_replay', last_run_id='r'),
                                      dict(status='replaying', last_run_id='s')]
        with self.assertRaises(ValueError):
            probe.clock(client)
