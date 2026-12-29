"""Synthetic Redis first adoption with no broker, storage or cluster."""
from copy import deepcopy
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from test_release import release, SHA
import gitops_cutover as cut
import runtime_code as code
import stream_probe


APP = code.REDIS
WATCH = code.WATCHER
RUN = 'example-run'
DIGEST = 'a' * 64


def maps():
    fields = ('RUN_ID', 'ACTION_TOPIC', 'REFINED_TOPIC', 'DATA06_REPLAY_SPEED',
              'DATA06_DECISION_ID_RETENTION_SECONDS', 'DATA06_STARTING_OFFSETS_JSON')
    values = {key: 'fixture' for key in fields}
    values.update(RUN_ID=RUN, REFINED_TOPIC='topic')
    return [dict(kind='ConfigMap', metadata=dict(name=k, uid=k), immutable=True, data=v)
            for k, v in [('redis-consumer-run', {'RUN_ID': 'stale'}), ('nov-full-20261212-run', values),
                         (code.MOUNTS[APP].config, {'redis_kafka.py': 'legacy'}),
                         (code.WATCHER_CONFIG, {key: 'source' for key in code.WATCHER_DIGESTS})]]


def active_job():
    return dict(kind='Job', metadata={'name': 'redis-db0-recovery-1'},
                spec=dict(template=dict(spec={'containers': [{}]})), status=dict(active=1))


def readback(snapshot, check):
    files = {uid: check.expected_files(name) for name, members in snapshot['members'].items() for uid in members}
    return dict(snapshot=snapshot, files=files, application_uid='redis', group_stable=True,
                partition_count=3, positions={'0': 3, '1': 24, '2': 8},
                owners={'p1': ['0'], 'p2': ['1'], 'p3': ['2']}, group=snapshot['inputs']['group'],
                topic=snapshot['inputs']['topic'], caught_up=True, replay_idle=True, recovery_idle=True,
                tasks_idle=True, training_idle=True, image_available=True, state_verified=True,
                admission_verified=True, owner='held')


class RedisHandover(unittest.TestCase):
    def setUp(self):
        import redis_handover as check
        self.check = check
        self.enterContext(patch.dict(os.environ, CD_REDIS_LEGACY_SHA256=code.LEGACY_DIGEST,
                                     CD_STREAM_RUN_ID=RUN, CD_GITOPS_ENABLED='true'))
        self.enterContext(patch.object(code, 'snapshot', return_value={
            code.MOUNTS[APP].config: {'redis_kafka.py': code.LEGACY_DIGEST},
            code.WATCHER_CONFIG: dict(code.WATCHER_DIGESTS)}))
        self.inputs = check.inputs(maps())
        self.snapshot = dict(inputs=self.inputs, image=code.LEGACY_IMAGE, revision=SHA,
                             members={APP: {'p1': 'a', 'p2': 'b', 'p3': 'c'}, WATCH: {'w1': 'd'}})
        self.proof = readback(self.snapshot, check)
        self.jobs = dict(kind='JobList', metadata={}, items=[])
        self.lock = dict(data=dict(owner='scoped-v1', **{s: 'held' for s in check.release_lock.SLOTS}))

    def test_explicit_run_and_all_original_hashes(self):
        self.assertEqual(self.inputs['run'], stream_probe.fingerprint(RUN))
        self.assertEqual(self.inputs['group'], stream_probe.fingerprint(RUN + '-redis-group'))
        self.assertNotIn(RUN, json.dumps(self.inputs))
        self.check.verify_inputs(self.inputs)
        self.inputs['code'][code.WATCHER_CONFIG]['partitioned_restart.py'] = DIGEST
        with self.assertRaises(ValueError):
            self.check.verify_inputs(self.inputs)

    def test_wrong_group_or_redirected_imports(self):
        for key in ('DATA06_REDIS_GROUP_ID', 'PYTHONPATH', 'PYTHONHOME'):
            items = maps()
            items[0]['data'][key] = 'invalid'
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check.inputs(items)
        items = maps()
        items[2]['immutable'] = False
        with self.assertRaises(ValueError):
            self.check.inputs(items)

    def test_observed_hash_never_authorizes(self):
        self.check.verify_inputs(self.inputs)
        with patch.dict(os.environ, CD_REDIS_LEGACY_SHA256=''):
            with self.assertRaises(ValueError):
                self.check.preflight(self.snapshot, self.proof, self.jobs, self.lock)
        with patch.dict(os.environ, CD_STREAM_RUN_ID='another'):
            with self.assertRaises(ValueError):
                self.check.preflight(self.snapshot, self.proof, self.jobs, self.lock)

    def test_preflight_blocks_missing_lock_or_active_recovery(self):
        self.check.preflight(self.snapshot, self.proof, self.jobs, self.lock)
        with patch.dict(self.lock['data'], redis='another'), self.assertRaises(RuntimeError):
            self.check.preflight(self.snapshot, self.proof, self.jobs, self.lock)
        self.jobs['items'].append(active_job())
        with self.assertRaisesRegex(ValueError, 'active'):
            self.check.preflight(self.snapshot, self.proof, self.jobs, self.lock)
        job = self.jobs['items'][0]
        job['spec']['suspend'] = True
        job['status']['active'] = 0
        with self.assertRaisesRegex(ValueError, 'suspend'):
            self.check.preflight(self.snapshot, self.proof, self.jobs, self.lock)

    def test_preflight_rejects_stale_or_missing_member_evidence(self):
        for key, value in [('files', {}), ('group', DIGEST), ('topic', DIGEST),
                           ('owners', {'p1': ['0'], 'p2': ['1'], 'p3': ['1']}),
                           ('positions', {'0': 5, '1': -1, '2': 1}),
                           ('positions', {'0': 5, '1': True, '2': 1}),
                           ('partition_count', 4), ('positions', {'0': 0, '1': 0}), ('snapshot', {})]:
            with self.subTest(key=key), patch.dict(self.proof, {key: value}), self.assertRaises(ValueError):
                self.check.preflight(self.snapshot, self.proof, self.jobs, self.lock)
        for member in ('p2', 'w1'):
            files = self.proof['files'][member]
            with patch.dict(files, {next(iter(files)): DIGEST}), self.assertRaises(ValueError):
                self.check.preflight(self.snapshot, self.proof, self.jobs, self.lock)

    def test_activation_requires_same_offsets_and_history(self):
        source = cut.registrations()[APP]['spec']['source']
        app = dict(metadata=dict(uid='redis'), spec=dict(source=source), status=dict(
            history=[dict(revision=SHA, source=source)],
            operationState=dict(phase='Succeeded', syncResult=dict(revision=SHA))))
        evidence = dict(before=deepcopy(self.proof), after=self.proof)
        self.check.activation(self.snapshot, evidence, app)
        with patch.dict(self.proof['owners'], {'p1': ['1'], 'p2': ['0']}), self.assertRaises(ValueError):
            self.check.activation(self.snapshot, evidence, app)
        with patch.dict(self.proof['positions'], {'2': 9}), self.assertRaises(ValueError):
            self.check.activation(self.snapshot, evidence, app)
        with patch.dict(app['status'], history=[]), self.assertRaises(ValueError):
            self.check.activation(self.snapshot, evidence, app)
        with patch.dict(evidence['before']['snapshot'], revision=DIGEST[:40]), self.assertRaises(ValueError):
            self.check.activation(self.snapshot, evidence, app)

    def test_runtime_paths_are_read_only_and_lf_normalized(self):
        for name in (APP, WATCH):
            with patch.object(Path, 'read_bytes', return_value=b'example\r\n'):
                result = stream_probe.redis_files(name)
            self.assertEqual(set(result), set(self.check.expected_files(name)))
            self.assertEqual(set(result.values()), {code.digest(b'example\n')})
        with self.assertRaises(ValueError):
            stream_probe.redis_files('other')

    def test_activation_cli_cannot_bypass_evidence(self):
        args = ['tool', 'enable', '--app', APP, '--revision', SHA]
        with patch('sys.argv', args), patch('sys.stderr'), patch.object(cut, 'operation') as operation, \
                self.assertRaises(SystemExit):
            cut.main()
        operation.assert_not_called()

    def test_consumer_entrypoint_shadow_is_blocking(self):
        pod = {'containers': [dict(name=APP, image=release.images.REPO + ':data06-sha-abcdef0@sha256:' + DIGEST,
                                   volumeMounts=[dict(name='overlay', mountPath='/opt/data06/stream.py')])]}
        with self.assertRaisesRegex(ValueError, 'shadowed'):
            code.redis_mode(pod)

    def test_cli_requires_an_unchanged_manual_application(self):
        import io
        import tempfile
        target = cut.registrations()[APP]
        repo = dict(repo=release.GITOPS_URL, project='default', type='git', connectionState=dict(status='Successful'))
        app = cut.operation('stage', target, {}, repo)
        app['metadata'].update(uid='redis', resourceVersion='9')
        source = app['spec']['source']
        app['status'] = dict(health=dict(status='Healthy'), sync=dict(
            revision=SHA, status='OutOfSync', comparedTo=dict(source=source)))
        proof = dict(before=self.proof, after=deepcopy(self.proof))
        lock = dict(self.lock, kind='ConfigMap', metadata=dict(name='team5-release-lock', namespace='default'))
        with tempfile.TemporaryDirectory() as folder:
            argv = ['tool', 'redis-preflight', '--app', APP, '--revision', SHA]
            for name, data in (('repo', repo), ('redis-evidence', proof), ('redis-lock', lock), ('redis-jobs', self.jobs)):
                path = Path(folder) / name
                path.write_text(json.dumps(data), encoding='utf8')
                argv.extend(['--' + name, str(path)])

            def invoke():
                apps = dict(kind='ApplicationList', metadata={}, items=[app])
                with patch.object(cut, 'redis_snapshot', return_value=self.snapshot), patch('sys.argv', argv), \
                        patch('sys.stdin', io.StringIO(json.dumps(apps))), patch('sys.stdout', new_callable=io.StringIO) as out:
                    cut.main()
                    return out.getvalue()
            self.assertIn('No sync', invoke())
            argv[1] = 'enable'
            with self.assertRaisesRegex(ValueError, 'successful Redis sync'):
                invoke()
            app['status'].update(history=[dict(revision=SHA, source=source)],
                                 operationState=dict(phase='Succeeded', syncResult=dict(revision=SHA)))
            app['status']['sync']['status'] = 'Synced'
            self.assertEqual(json.loads(invoke())[-1]['path'], '/spec/syncPolicy/automated')
            app['spec']['syncPolicy']['automated'] = {}
            with self.assertRaises(ValueError):
                invoke()

    def test_source_checks_include_image_entrypoints(self):
        from test_release import DISPATCH
        script = (DISPATCH / 'smoke.sh').read_text(encoding='utf8')
        line, = [line for line in script.splitlines() if "redis-consumer) files=" in line]
        for filename in ('redis_kafka.py', 'replay_policy.py', 'stream.py', 'redis_recovery_ready.py'):
            self.assertIn('data06/' + filename, line)
        with patch.object(stream_probe, 'redis_files', return_value={'file': DIGEST}), \
                patch('builtins.print') as out:
            stream_probe.main(WATCH, 'files')
        self.assertEqual(json.loads(out.call_args.args[0]), {'file': DIGEST})
