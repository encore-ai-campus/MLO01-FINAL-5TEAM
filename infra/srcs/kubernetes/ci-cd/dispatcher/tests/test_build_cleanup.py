"""Local-only CronJob, ledger, Docker and registry tests with no live clients."""
from datetime import datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import yaml

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from cleanup import launch, prune
import detect_changes

BASE = HERE / 'cleanup'
NOW = 1800000000
WHEN = datetime(2026, 12, 31, 2, 0, tzinfo=launch.SEOUL)


def digest(n):
    return 'sha256:' + str(n)*64


def image(n):
    tag = 'api-sha-' + str(n)*7
    return dict(Id=digest(n), Created=NOW - n*prune.DAY - 1,
                RepoTags=[prune.REPO + ':' + tag, 'team5-api-ci-123-456:' + tag],
                RepoDigests=[prune.REPO + '@' + digest(n)],
                Config={'Labels': {'org.opencontainers.image.revision': str(n)*40}})


def pods(*items):
    return {'items': list(items), 'metadata': {}}


def pod(name='agent', phase='Running'):
    return dict(metadata=dict(name=name), status=dict(phase=phase),
                spec=dict(volumes=[{'persistentVolumeClaim': {'claimName': 'team5-jenkins-build'}}]))


class Gate(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for n, key in enumerate(('ci', 'cd'), 1):
            (self.root / key).mkdir()
            entry = dict(digest=digest(n), image=prune.REPO + ':api-sha-' + str(n)*7 + '@' + digest(n))
            data = dict(schema=1, phase=key, services={'backend': entry})
            (self.root / key / 'success.json').write_text(json.dumps(data))
        self.worker = yaml.safe_load((BASE / 'worker.yaml').read_bytes())
        self.api = self.enterContext(patch.object(launch, 'api'))

    def test_idle_creates_only_pinned_daily_job(self):
        data = dict(schema=1, candidate=dict(images={'web': {'image': 'web@' + digest(3)}}))
        (self.root / 'cd/pending-cd.json').write_text(json.dumps(data))
        self.api.side_effect = [pods(), self.worker, pods(), {'kind': 'Job'}]
        self.assertIn('created', launch.launch(WHEN, self.root))
        method, path, job = self.api.call_args.args
        self.assertEqual((method, path), ('POST', '/apis/batch/v1/namespaces/ci-cd/jobs'))
        self.assertEqual(job['metadata']['name'], 'jenkins-build-cleanup-20261231')
        pins = job['spec']['template']['metadata']['annotations']['cleanup.team5/pins']
        self.assertEqual(set(pins.split(',')), {digest(1), digest(2), digest(3)})

    def test_skip_active_pending_terminating_and_new_ci(self):
        terminating = pod(phase='Failed')
        terminating['metadata']['deletionTimestamp'] = 'now'
        for current in (pod(), pod(phase='Pending'), terminating,
                        dict(metadata=dict(name='team5-ci-106-agent'), status={}, spec={})):
            self.api.side_effect = [pods(current)]
            self.assertIn('skip', launch.launch(WHEN, self.root))
        self.api.side_effect = [pods(), self.worker, pods(pod())]
        self.assertIn('skip', launch.launch(WHEN, self.root))
        self.assertFalse(any(c.args[0] == 'POST' for c in self.api.call_args_list))

    def test_stale_or_duplicate_schedule(self):
        self.assertIn('skip', launch.launch(WHEN.replace(minute=10), self.root))
        self.api.assert_not_called()
        self.api.side_effect = [pods(), self.worker, pods(), None]
        self.assertIn('already', launch.launch(WHEN, self.root))

    def test_damaged_or_missing_receipts_stop_before_submission(self):
        for value in ('{}', 'invalid'):
            (self.root / 'cd/success.json').write_text(value)
            self.api.side_effect = [pods(), self.worker]
            with self.assertRaises((KeyError, ValueError)):
                launch.launch(WHEN, self.root)
        self.assertFalse(any(c.args[0] == 'POST' for c in self.api.call_args_list))

    def test_inventory_failure_stops_submission(self):
        self.api.return_value = {'metadata': {'continue': 'next'}, 'items': []}
        with self.assertRaises(ValueError):
            launch.launch(WHEN, self.root)


class Rotation(unittest.TestCase):
    def setUp(self):
        self.engine = self.enterContext(patch.object(prune, 'docker'))
        self.remote = self.enterContext(patch.object(prune, 'remote', return_value=digest(3)))
        self.enterContext(patch.object(prune, 'token', return_value='fixture'))
        self.enterContext(patch.object(prune, 'free', side_effect=[10, 40]))
        self.enterContext(patch.object(prune.time, 'time', return_value=NOW))
        self.enterContext(patch.object(Path, 'is_file', return_value=True))
        self.engine.side_effect = self.respond
        self.images = [image(n) for n in range(1, 5)]
        self.containers = []
        self.deleted = []
        self.cache = []

    def respond(self, path, method='GET'):
        if path == '/info':
            return {'DockerRootDir': str(Path('/var/lib/docker'))}
        if path == '/containers/json?all=1':
            return self.containers
        if path == '/images/json':
            return self.images
        if method == 'DELETE':
            self.deleted.append(path)
            return []
        if method == 'POST' and path.startswith('/build/prune?'):
            self.cache.append(parse_qs(path.split('?')[1]))
            return {'SpaceReclaimed': 0}
        if path.startswith('/images/') and path.endswith('/json'):
            return self.images[2]
        self.fail(path)

    def test_preserve_two_recent_and_pinned_delete_only_matching_aliases(self):
        prune.cleanup({digest(4)})
        self.remote.assert_called_once_with('api-sha-3333333', 'fixture')
        self.assertEqual(self.deleted, ['/images/' + ref + '?force=false&noprune=true'
                                        for ref in reversed(image(3)['RepoTags'])])
        self.assertEqual(self.cache[0]['all'], ['false'])
        self.assertEqual(json.loads(self.cache[0]['filters'][0]), {'until': ['24h']})

    def test_age_ties_and_other_repositories(self):
        for n, row in enumerate(self.images):
            row['Created'] = NOW - n*1000
        self.assertFalse(list(prune.candidates(self.images, set(), NOW)))
        for row in self.images:
            row['Created'] = NOW - 3*prune.DAY
        self.assertFalse(list(prune.candidates(self.images, set(), NOW)))
        other = image(9)
        other['RepoTags'] = ['unrelated:api-sha-9999999']
        self.assertFalse(list(prune.candidates(self.images + [other], set(), NOW)))

    def test_unpublished_mismatch_and_stopped_container_are_kept(self):
        item = ('api-sha-3333333', digest(3), digest(3))
        for value in (None, digest(8)):
            self.remote.return_value = value
            self.assertFalse(prune.remove(item, 'fixture'))
        self.remote.return_value = digest(3)
        self.containers = [dict(State='exited', ImageID=digest(3))]
        self.assertFalse(prune.remove(item, 'fixture'))
        self.assertFalse(self.deleted)

    def test_unknown_alias_or_label_keeps_entire_group(self):
        self.images[2]['RepoTags'].append('other:latest')
        prune.cleanup({digest(4)})
        self.assertFalse(self.deleted)
        info = image(3)
        info['Config']['Labels'] = {}
        self.assertFalse(prune.aliases('api-sha-3333333', digest(3), digest(3), info))

    def test_registry_error_aborts_without_cache_prune(self):
        self.remote.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            prune.cleanup({digest(4)})
        self.assertFalse(self.cache or self.deleted)

    def test_active_daemon_wrong_disk_and_missing_pins(self):
        with self.assertRaises(ValueError):
            prune.cleanup(set())
        self.containers = [dict(State='running', ImageID=digest(1))]
        with self.assertRaises(RuntimeError):
            prune.cleanup({digest(4)})
        self.engine.side_effect = None
        self.engine.return_value = {'DockerRootDir': '/other'}
        with self.assertRaises(RuntimeError):
            prune.cleanup({digest(4)})
        self.assertFalse(self.deleted or self.cache)

    def test_alias_race_aborts(self):
        self.engine.side_effect = [[], image(3), image(7)]
        with self.assertRaises(RuntimeError):
            prune.remove(('api-sha-3333333', digest(3), digest(3)), 'fixture')
        self.assertTrue(all(len(c.args) == 1 for c in self.engine.call_args_list))


class Manifests(unittest.TestCase):
    def test_scheduling_and_mutual_exclusion(self):
        check = yaml.safe_load((BASE / 'cronjob.yaml').read_bytes())['spec']
        self.assertEqual((check['schedule'], check['timeZone'], check['concurrencyPolicy']),
                         ('0 2 * * *', 'Asia/Seoul', 'Forbid'))
        gate = check['jobTemplate']['spec']['template']['spec']
        self.assertTrue(all(v['persistentVolumeClaim']['readOnly'] for v in gate['volumes']
                            if 'persistentVolumeClaim' in v))
        spec = yaml.safe_load((BASE / 'worker.yaml').read_bytes())['spec']
        self.assertTrue(spec['suspend'])
        worker = spec['jobTemplate']['spec']['template']
        self.assertFalse(worker['spec']['automountServiceAccountToken'])
        batch = yaml.safe_load((HERE / 'batch-agent.yaml').read_bytes())
        for this, other in ((worker, batch), (batch, worker)):
            rules = this['spec']['affinity']['podAntiAffinity']['requiredDuringSchedulingIgnoredDuringExecution']
            self.assertEqual(rules[0]['topologyKey'], 'kubernetes.io/hostname')
            expr = rules[0]['labelSelector']['matchExpressions'][0]
            self.assertIn(other['metadata']['labels'][expr['key']], expr['values'])

    def test_no_service_deployment_selected(self):
        paths = [detect_changes.K8S + 'ci-cd/dispatcher/cleanup/' + p.name for p in BASE.iterdir() if p.is_file()]
        plan = detect_changes.plan(paths, detect_changes.load_rules())
        self.assertIn('dispatcher', plan['ci']['checks'])
        self.assertFalse(plan['unmapped'] or plan['ci']['builds'] or any(plan['cd_candidates'].values()))

    @unittest.skipUnless(shutil.which('kubectl'), 'offline kustomize unavailable')
    def test_render_and_access(self):
        rendered = subprocess.check_output(['kubectl', 'kustomize', str(BASE)])
        docs = list(yaml.safe_load_all(rendered))
        self.assertEqual(len(docs), 8)
        cm, = [d for d in docs if d['kind'] == 'ConfigMap']
        for doc in docs:
            if doc['kind'].startswith('ValidatingAdmissionPolicy'):
                self.assertNotIn('namespace', doc['metadata'])
            else:
                self.assertEqual(doc['metadata']['namespace'], 'ci-cd')
            if doc['kind'] == 'CronJob':
                pod = doc['spec']['jobTemplate']['spec']['template']['spec']
                self.assertIn(cm['metadata']['name'], [v['configMap']['name'] for v in pod['volumes'] if 'configMap' in v])
        role, = [d for d in docs if d['kind'] == 'Role']
        self.assertEqual([(x['resources'], x['verbs']) for x in role['rules']],
                         [(['pods'], ['list']), (['cronjobs'], ['get']), (['jobs'], ['create'])])
