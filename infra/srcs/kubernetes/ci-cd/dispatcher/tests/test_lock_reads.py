"""Offline Jenkins lock reads through the forced command, with no SSH or cluster."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_job_guard import inventory, listing, paused
import job_guard
import policy_checks


def pair(name):
    return ('validatingadmissionpolicy/' + name, 'validatingadmissionpolicybinding/' + name)


PIPELINE = pair('team5-release-lock')
REDIS = pair('team5-release-lock-redis')
MARKER = 'not-for-the-client'


def pod(job, phase='Running'):
    ref = dict(kind='Job', name=job['metadata']['name'], uid=job['metadata']['uid'])
    return dict(kind='Pod', metadata=dict(name='p', namespace='default', uid='pod-uid',
                                         ownerReferences=[ref], labels={'other': MARKER}),
                spec=dict(containers=[dict(args=[MARKER])]), status=dict(phase=phase, message=MARKER))


class LockReads(unittest.TestCase):
    def setUp(self):
        self.job = paused('old-producer', '--replay-run-id', MARKER)
        self.job['metadata']['annotations'] = {'other': MARKER}
        self.job['status'].update(active=0, ready=0, terminating=0)
        self.job['status']['conditions'][0]['message'] = MARKER
        self.jobs = listing(self.job)
        self.guard = inventory()
        self.cd = Mock()
        self.cd.get.side_effect = self.read
        self.upstream = Mock(side_effect=self.fetch)

    def fetch(self, *keys):
        if keys == ('jobs',):
            return self.jobs
        if keys == ('pods',):
            return self.guard['pods']
        return listing(*(o for o in self.guard['policies']['items']
                         if o['kind'].lower() + '/' + o['metadata']['name'] in keys))

    def query(self, q):
        from lock_reads import LockInventory
        result = LockInventory(self.upstream).read(q)
        wire = json.dumps(result)
        self.assertNotIn(MARKER, wire)
        return json.loads(wire)

    def read(self, *keys):
        return self.query(['get', *keys, '-o', 'json'])

    def test_job_fields_without_original_commands_or_messages(self):
        self.jobs['metadata']['resourceVersion'] = '10'
        self.job['spec']['template']['spec']['containers'][0]['env'] = [dict(name='OTHER', value=MARKER)]
        self.job['spec']['template']['metadata'] = dict(labels={'app': 'day-close', 'extra': MARKER})
        result = self.read('jobs')
        row, = job_guard.items(result, 'Job')
        self.assertEqual(result['metadata'], {'resourceVersion': '10'})
        self.assertEqual(row['kind'], 'Job')
        self.assertEqual(row['spec']['template']['spec']['containers'], [dict(args=['replay'])])
        self.assertEqual(row['status']['conditions'], [dict(type='Suspended', status='True')])
        self.assertTrue(job_guard.stopped(row))
        self.assertEqual(job_guard.scopes(row), {'pipeline'})

    def test_active_and_terminating_jobs_cannot_pass(self):
        for key in ('active', 'ready', 'terminating'):
            with self.subTest(key=key), patch.dict(self.job['status'], {key: 1}):
                self.assertTrue(job_guard.blocking(self.read('jobs'), get=self.read))
        self.job['spec']['suspend'] = False
        self.assertTrue(job_guard.blocking(self.read('jobs'), get=self.read))
        self.upstream.assert_called_with('jobs')

    def test_pod_projection_keeps_owner_and_operator_identity(self):
        item = pod(self.job)
        item['metadata']['labels'].update({'sparkoperator.k8s.io/app-name': 'operator', 'app': 'driver'})
        self.guard['pods'] = listing(item)
        projected, = job_guard.items(self.read('pods'), 'Pod')
        self.assertNotIn('spec', projected)
        self.assertEqual(projected['metadata']['labels']['sparkoperator.k8s.io/app-name'], 'operator')
        self.assertTrue(job_guard.attached(projected, self.job))
        self.assertFalse(policy_checks.lock_activity(self.cd, 'pipeline')['pipeline_idle'])
        item['status']['phase'] = 'Succeeded'
        self.assertTrue(policy_checks.lock_activity(self.cd, 'pipeline')['pipeline_idle'])
        item['metadata']['deletionTimestamp'] = 'now'
        self.assertFalse(policy_checks.lock_activity(self.cd, 'pipeline')['pipeline_idle'])

    def test_pod_legacy_and_current_job_labels_only(self):
        item = pod(self.job)
        del item['metadata']['ownerReferences']
        self.guard['pods'] = listing(item)
        for key, source in [('job-name', 'name'), ('controller-uid', 'uid')]:
            for prefix in ('', 'batch.kubernetes.io/'):
                with patch.dict(item['metadata']['labels'], {prefix + key: self.job['metadata'][source]}):
                    self.assertFalse(policy_checks.lock_activity(self.cd, 'pipeline')['pipeline_idle'])

    def test_accepts_only_expected_policy_pairs(self):
        for keys in (PIPELINE, REDIS, PIPELINE + REDIS):
            result = self.read(*keys)
            self.upstream.assert_called_with(*keys)
            self.assertTrue(job_guard.covered(result, {k.split('/')[1] for k in keys}))

    def test_other_reads_options_and_writes_never_reach_get(self):
        for keys in (PIPELINE[:1], PIPELINE[::-1], REDIS + PIPELINE, PIPELINE + PIPELINE,
                     PIPELINE + ('secrets',), pair('team5-release-lock-airflow'), pair('foreign'),
                     ('validatingadmissionpolicies',), ('pods', '-A'), ('jobs', 'other'), ('secrets',),
                     ('jobs', '--kubeconfig=other'), ('pods', '--as=admin'), ('pods', '-l', 'app=other'),
                     ('pods', '--raw=/'), ('jobs', '--watch'), ('jobs', ';', 'id')):
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                self.read(*keys)
        for query in (['patch', 'jobs', '-o', 'json'], ['get', 'pods', '-o', 'yaml'],
                      ['get', *PIPELINE, '-o', 'json', '--watch'], [], ['get']):
            with self.assertRaises(ValueError):
                self.query(query)
        self.upstream.assert_not_called()

    def test_policy_drift_stale_and_warnings_still_hold(self):
        policy, binding = self.guard['policies']['items'][:2]
        policy['metadata']['annotations'] = {'other': MARKER}
        warning = dict(typeChecking=dict(expressionWarnings=[dict(warning=MARKER)]))
        for obj, values in [(policy['status'], warning), (policy['status'], dict(observedGeneration=1)),
                            (policy['status'], dict(typeChecking=None)),
                            (policy['spec'], dict(failurePolicy='Ignore')),
                            (binding['spec'], dict(validationActions=['Audit'])),
                            (binding['spec'], dict(matchResources={'namespaceSelector': {}})),
                            (binding['metadata'], dict(deletionTimestamp='now'))]:
            with patch.dict(obj, values):
                self.assertFalse(policy_checks.lock_activity(self.cd, 'pipeline')['pipeline_idle'])
        self.assertNotIn(('pods',), [call.args for call in self.upstream.call_args_list])

    def test_no_unrequested_duplicate_or_missing_object_returned(self):
        policy, binding = self.guard['policies']['items'][:2]
        for objects in ([policy], [policy, policy], [policy, binding, self.guard['policies']['items'][2]],
                        [policy, self.guard['policies']['items'][3]], [dict(policy, kind='Secret'), binding]):
            self.upstream.side_effect = None
            self.upstream.return_value = listing(*objects)
            with self.assertRaises(ValueError):
                self.read(*PIPELINE)

    def test_partial_and_wrong_inventories_fail_closed(self):
        self.upstream.side_effect = None
        for raw in (dict(items=[]), dict(listing(), metadata={'continue': MARKER}),
                    dict(listing(), metadata={'remainingItemCount': 1}), dict(listing(), items=None),
                    dict(listing(), kind='SecretList'), listing(dict(self.job, kind='Secret'))):
            self.upstream.return_value = raw
            with self.assertRaises(ValueError):
                self.read('jobs')
        for keys, item in [(('jobs',), self.job), (('pods',), pod(self.job))]:
            self.upstream.return_value = listing(item)
            with patch.dict(item['metadata'], namespace='other'), self.assertRaises(ValueError):
                self.read(*keys)

    def test_four_paused_jobs_old_policy_hold_and_new_policy_recheck(self):
        self.jobs = listing(paused('day-close-1'), self.job, paused('a', 'replay'), paused('b', 'replay'),
                            paused('unrelated-one'), paused('unrelated-two'))
        policy = self.guard['policies']['items'][0]
        rule, = policy['spec']['matchConstraints']['resourceRules']
        with patch.dict(rule, operations=['CREATE']):
            self.assertEqual(len(job_guard.blocking(self.read('jobs'), get=self.read)), 4)
        policy_checks.check_lock_activity(self.cd, ('pipeline', 'redis'))
        self.jobs['items'][2]['spec']['suspend'] = False
        with self.assertRaises(policy_checks.Deferred):
            policy_checks.check_lock_activity(self.cd, ('pipeline',))

    def test_job_with_two_scopes_requires_both_policies(self):
        self.job['metadata']['labels'] = dict(app='redis-recovery-old')
        self.assertEqual(job_guard.blocking(self.read('jobs'), get=self.read), [])
        self.upstream.assert_any_call(*PIPELINE, *REDIS)
        self.guard['policies']['items'][3]['spec']['validationActions'] = ['Warn']
        self.assertTrue(job_guard.blocking(self.read('jobs'), get=self.read))

    def test_redis_only_never_queries_the_pipeline_pair(self):
        self.jobs = listing(paused('redis-db0-idle'))
        self.assertTrue(policy_checks.lock_activity(self.cd, 'redis')['redis_idle'])
        self.assertEqual([call.args for call in self.upstream.call_args_list], [('jobs',), REDIS, ('pods',)])

    def test_read_error_never_returns_an_empty_inventory(self):
        self.upstream.side_effect = RuntimeError('unavailable')
        with self.assertRaises(RuntimeError):
            policy_checks.lock_activity(self.cd, 'pipeline')

    def test_no_changes_to_input(self):
        before = deepcopy(self.guard)
        self.read(*PIPELINE)
        self.assertEqual(before, self.guard)


# Minimal copy of the 11-107 read branch. Other operations are inert sentinels.
ORIGINAL = """import json
import shlex

def require(x):
    if not x: raise ValueError('unsupported')

def get(*args):
    return DATA[args]

def reads(q):
    k=q[1]
    if k in ('configmap','secret'): return 'existing-key-filter'
    if q==['get','pvc','delta-state','-o','jsonpath={.status.phase}']: return 'existing-pvc'
    require(q[-2:]==['-o','json'])
    f=q[2:-2]
    if not f and k in ('pods','jobs'):
        rows=get(k)['items']
        if k=='jobs':return json.dumps(dict(items=list(map(job,rows))))
        return json.dumps(dict(items=[dict(metadata=meta(i),status=keep(i['status'],'phase')) for i in rows]))
    if k=='sparkapplications.sparkoperator.k8s.io':
        return 'existing-spark'
    if k=='pods' and f==['-l','app=frontend']: return 'existing-filter'
    raise ValueError('unsupported')

def dispatch(raw,stdin):
    a=shlex.split(raw)
    require(a[:3]==['kubectl','-n','default'])
    q=a[3:]
    if q[0]=='get':return reads(q)
    if q[0]=='patch':return 'existing-patch-check'
    raise ValueError('unsupported')
"""


class StageReads(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / 'dispatch.py'
        self.staged = self.root / 'dispatch.review.py'
        self.source.write_text(ORIGINAL, encoding='utf8', newline='\n')

    def prepare(self, original=ORIGINAL):
        import prepare_lock_reads as stage
        reviewed = hashlib.sha256(original.encode()).hexdigest()[:12]
        with patch.object(stage, 'REVIEWED', reviewed):
            stage.prepare(self.source, self.staged)

    def test_staged_dispatch_supports_jenkins_get(self):
        import shlex
        self.prepare()
        data = {('jobs',): listing(paused('day-close-test')), PIPELINE: listing(*inventory()['policies']['items'][:2]),
                ('pods',): listing()}
        dispatch = runpy.run_path(str(self.staged), init_globals={'DATA': data})['dispatch']

        import rollout
        with patch.object(rollout, 'remote', side_effect=lambda *args: dispatch(shlex.join(args), None)):
            self.assertEqual(job_guard.blocking(rollout.get('jobs'), get=rollout.get), [])
        self.assertEqual(self.source.read_text(encoding='utf8'), ORIGINAL)

    def test_existing_commands_keep_their_original_checks(self):
        self.prepare()
        dispatch = runpy.run_path(str(self.staged))['dispatch']
        prefix = 'kubectl -n default '
        for cmd, expected in [('get pods -l app=frontend -o json', 'existing-filter'),
                              ('get configmap team5-release-lock -o json', 'existing-key-filter'),
                              ('get pvc delta-state -o jsonpath={.status.phase}', 'existing-pvc'),
                              ('get sparkapplications.sparkoperator.k8s.io -o json', 'existing-spark'),
                              ('patch configmap', 'existing-patch-check')]:
            self.assertEqual(dispatch(prefix + cmd, None), expected)
        for cmd in ['kubectl get jobs -o json', 'kubectl -n other get pods -o json', prefix + 'delete jobs',
                    prefix + 'get jobs --watch -o json', prefix + 'get pods -o json ; id',
                    prefix + 'get validatingadmissionpolicies -o json', prefix + 'get pods -l app=other -o json']:
            with self.assertRaises(ValueError):
                dispatch(cmd, None)

    def test_wrong_source_or_duplicate_branch_is_refused(self):
        import prepare_lock_reads as stage
        with self.assertRaises(ValueError):
            stage.prepare(self.source, self.staged)
        for variant in (ORIGINAL + ORIGINAL, ORIGINAL.replace("rows=get(k)", "rows=something(k)")):
            self.source.write_text(variant, encoding='utf8')
            with self.assertRaises(ValueError):
                self.prepare(variant)
        self.assertFalse(self.staged.exists())

    def test_existing_destination_is_preserved(self):
        self.staged.write_text(MARKER, encoding='utf8')
        with self.assertRaises(FileExistsError):
            self.prepare()
        self.assertEqual(self.staged.read_text(encoding='utf8'), MARKER)
