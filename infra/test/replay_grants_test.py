"""Test the new-run permission gate without contacting Kubernetes, RustFS or curl."""
import base64
from copy import deepcopy
import json
import subprocess
import unittest
from unittest.mock import patch
from urllib.parse import unquote

from infra.srcs.kubernetes.replay import start
from infra.srcs.support.rustfs import airflow_replay as ar


def encoded(text):
    return base64.b64encode(text.encode()).decode()


def fixture(name):
    return dict(AWS_ACCESS_KEY_ID=encoded(name), AWS_SECRET_ACCESS_KEY=encoded('fixture-only'))


class ReplayGrantTest(unittest.TestCase):
    def setUp(self):
        self.run = 'nov-example'
        self.train = dict(ar.schedule(self.run), AWS_DEFAULT_REGION='us-east-1',
                          MODEL_BUCKET=ar.BUCKET, AWS_ENDPOINT_URL_S3=ar.ENDPOINT)
        self.secrets = {'airflow-model-access': fixture('air'), 'mlflow-env': fixture('reg'),
                        'rustfs-replay-grant': dict(fixture('manager'), AIRFLOW_ACCESS_KEY_ID=encoded('air'),
                                                   MLFLOW_ACCESS_KEY_ID=encoded('reg'))}
        self.policies = {'original': {'Version': '2012-10-17', 'Statement': []}}
        self.attached = {'air': {'original'}, 'reg': {'original'}}
        self.writes = []
        self.denied = set()
        self.day = 'day-close/nov-example/'
        self.first = 'trials/nov-example-2019112700/rec_model/'
        self.last = 'trials/nov-example-2019120318/conversion_model/'
        self.created = []
        self.admin_reads = 0
        for obj, attr, handler in [
            (start, 'verify_link', None), (start, 'idle', None),
            (start, 'read_object', self.read), (subprocess, 'run', self.command),
            (subprocess, 'check_output', self.config),
            (subprocess, 'Popen', AssertionError('External process')),
        ]:
            mock = patch.object(obj, attr, side_effect=handler)
            mock.start()
            self.addCleanup(mock.stop)

    def config(self, cmd):
        self.assertIn('configmap', cmd)
        return json.dumps(dict(data=dict(RUN_ID=self.run, DATA06_REPLAY_SPEED='10')))

    def read(self, kube, kind, name):
        if kind == 'configmap':
            self.assertEqual(name, 'airflow-training')
            return dict(data=self.train)
        if name == 'rustfs-replay-grant':
            self.assertIn('ci-cd', kube)
            self.admin_reads += 1
        return dict(data=self.secrets[name])

    def command(self, cmd, **kwargs):
        if cmd[0] == 'kubectl':
            self.assertIn('create', cmd)
            self.assertNotIn(b'fixture-only', kwargs['input'])
            self.created.append(cmd)
            return
        self.assertEqual(cmd[0], 'curl')
        self.assertNotIn('fixture-only', str(cmd))
        self.assertNotIn('manager', str(cmd))
        lines = dict(l.split(' = ', 1) for l in kwargs['input'].decode().splitlines())
        who = json.loads(lines['user']).split(':')[0]
        if who == 'manager':
            url = json.loads(lines['url']).split('/rustfs/admin/v3/')[1]
            body = json.loads(json.loads(lines['data-binary'])) if 'data-binary' in lines else None
            result = self.admin(cmd[cmd.index('--request') + 1], url, body)
            return subprocess.CompletedProcess(cmd, 0, json.dumps(result).encode() + b'\n200')
        prefix = cmd[-1].split(ar.BUCKET + '/')[1].split('permission-check-')[0]
        action = 's3:PutObject' if 'PUT' in cmd else 's3:GetObject'
        return self.probe(who, prefix, action)

    def probe(self, who, prefix, action):
        if (who, prefix, action) in self.denied and not self.allowed(who, prefix, action):
            data = b'<Error><Code>AccessDenied</Code></Error>\n403'
        elif action == 's3:PutObject':
            data = b'<Error><Code>NoSuchUpload</Code></Error>\n404'
        else:
            data = b'<Error><Code>NoSuchKey</Code></Error>\n404'
        return subprocess.CompletedProcess([], 0, data)

    def allowed(self, who, prefix, action):
        return any(action in rule['Action'] and ar.ARN + prefix + '*' in rule['Resource']
                   for name in self.attached[who] for rule in self.policies[name]['Statement'])

    def admin(self, method, path, body):
        if method == 'GET':
            if path == 'list-canned-policies':
                return self.policies
            self.assertTrue(path.startswith('user-info?accessKey='))
            who = unquote(path.split('=')[1])
            return dict(status='enabled', policyName=','.join(sorted(self.attached[who])))
        self.writes.append((method, path))
        if method == 'PUT':
            self.assertTrue(path.startswith('add-canned-policy?name='))
            name = path.split('=')[1]
            self.assertNotIn(name, self.policies)
            self.policies[name] = body
        else:
            self.assertEqual((method, path), ('POST', 'idp/builtin/policy/attach'))
            self.assertEqual(set(body), {'user', 'policies'})
            self.attached[body['user']].update(body['policies'])
        return {}

    def submit(self, linked=True):
        job = dict(spec=dict(template=dict(spec=dict(containers=[{}]))))
        start.submit(self.run, job, '10', linked=linked)

    def test_only_missing_actions_and_idempotent_retry(self):
        self.denied = {('air', self.day, 's3:GetObject'), ('air', self.first, 's3:PutObject'),
                       ('reg', self.last, 's3:GetObject')}
        before = deepcopy(self.policies['original'])
        self.submit()
        self.assertEqual(len(self.created), 1)
        for who in ('air', 'reg'):
            self.assertIn('original', self.attached[who])
            self.assertEqual(len(self.attached[who]), 2)
        self.assertEqual(before, self.policies['original'])
        actual = {(who, resource[len(ar.ARN):-1], action)
                  for who, names in self.attached.items() for name in names
                  for item in self.policies[name]['Statement']
                  for action in item['Action'] for resource in item['Resource']}
        self.assertEqual(actual, self.denied)
        self.assertEqual(len(self.writes), 4)
        self.submit()
        self.assertEqual(len(self.writes), 4)
        self.assertEqual(self.admin_reads, 1)

    def test_no_missing_grants_does_not_load_admin(self):
        self.submit()
        self.assertEqual(self.admin_reads, 0)
        self.assertFalse(self.writes)

    def test_unlinked_denial_never_applies(self):
        self.denied.add(('air', self.day, 's3:GetObject'))
        with self.assertRaises(RuntimeError):
            self.submit(linked=False)
        self.assertFalse(self.admin_reads or self.writes or self.created)

    def test_wrong_target_blocks_both_before_writes(self):
        self.denied = {('air', self.day, 's3:GetObject'), ('reg', self.last, 's3:PutObject')}
        self.secrets['rustfs-replay-grant']['MLFLOW_ACCESS_KEY_ID'] = encoded('unrelated')
        with self.assertRaises(RuntimeError):
            self.submit()
        self.assertFalse(self.writes or self.created)

    def test_network_error_after_denial_does_not_grant(self):
        self.denied.add(('air', self.day, 's3:GetObject'))
        with patch.object(self, 'probe', side_effect=[self.probe('air', self.day, 's3:GetObject'),
                                                      subprocess.TimeoutExpired('curl', 5)]):
            with self.assertRaisesRegex(RuntimeError, 'probe failed'):
                self.submit()
        self.assertFalse(self.admin_reads or self.writes or self.created)

    def test_postcheck_still_denied_stops_even_after_attach(self):
        self.denied.add(('air', self.day, 's3:GetObject'))
        with patch.object(self, 'allowed', return_value=False):
            with self.assertRaises(RuntimeError):
                self.submit()
        self.assertEqual(len(self.writes), 2)
        self.assertFalse(self.created)

    def test_wrong_signature_never_grants(self):
        bad = b'<Error><Code>SignatureDoesNotMatch</Code></Error>\n403'
        with patch.object(self, 'probe', return_value=subprocess.CompletedProcess([], 0, bad)):
            with self.assertRaises(RuntimeError):
                self.submit()
        self.assertFalse(self.admin_reads or self.writes or self.created)

    def test_policy_conflict_does_not_replace(self):
        self.denied.add(('air', self.day, 's3:GetObject'))
        self.submit()
        self.attached['air'] = {'original'}
        name = next(key for key in self.policies if key != 'original')
        self.policies[name]['Statement'][0]['Resource'] = [ar.ARN + 'unrelated/*']
        self.writes.clear()
        with self.assertRaisesRegex(RuntimeError, 'overwrite'):
            self.submit()
        self.assertFalse(self.writes)
        self.assertEqual(len(self.created), 1)

    def test_interrupted_attach_reuses_identical_policy(self):
        self.denied.add(('reg', self.first, 's3:PutObject'))
        api = self.admin

        def interrupt(method, path, body):
            if method == 'POST':
                raise subprocess.TimeoutExpired('curl', 10)
            return api(method, path, body)

        with patch.object(self, 'admin', side_effect=interrupt):
            with self.assertRaises(RuntimeError):
                self.submit()
        self.assertFalse(self.created)
        self.assertEqual(self.attached['reg'], {'original'})
        self.submit()
        self.assertEqual([m for m, _ in self.writes], ['PUT', 'POST'])
        self.assertEqual(len(self.created), 1)

    def test_no_attach_after_concurrent_change(self):
        self.denied.add(('reg', self.first, 's3:GetObject'))
        api = self.admin

        def change(method, path, body):
            response = api(method, path, body)
            if method == 'PUT':
                self.attached['reg'].add('manual')
            return response

        with patch.object(self, 'admin', side_effect=change):
            with self.assertRaisesRegex(RuntimeError, 'bindings changed'):
                self.submit()
        self.assertEqual(self.attached['reg'], {'original', 'manual'})
        self.assertEqual([m for m, _ in self.writes], ['PUT'])
        self.assertFalse(self.created)

    def test_outside_scope_rejected(self):
        from infra.srcs.support.rustfs import replay_grants
        for path, operation in [('day-close/nov-example/*', 's3:PutObject'),
                                ('trials/*', 's3:GetObject'),
                                ('trials/other-2019112700/rec_model/*', 's3:GetObject'),
                                (self.last + '*', 's3:DeleteObject')]:
            with self.assertRaises(ValueError):
                replay_grants.delta(self.run, start.retraining_end('10'), 'airflow-model-access',
                                    {(ar.ARN + path, operation)})
        with self.assertRaises(ValueError):
            replay_grants.delta(self.run, start.retraining_end('10'), 'mlflow-env',
                                {(ar.ARN + self.day + '*', 's3:GetObject')})

    def test_missing_management_credentials_do_not_grant(self):
        self.denied.add(('reg', self.last, 's3:GetObject'))
        del self.secrets['rustfs-replay-grant']['AWS_SECRET_ACCESS_KEY']
        with self.assertRaisesRegex(ValueError, 'credentials'):
            self.submit()
        self.assertFalse(self.writes or self.created)
