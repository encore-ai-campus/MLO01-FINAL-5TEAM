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
