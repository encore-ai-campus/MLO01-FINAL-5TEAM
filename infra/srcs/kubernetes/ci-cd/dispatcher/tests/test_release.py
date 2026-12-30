"""Full candidate → CD policy → real Kustomize, without a cluster or credentials."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

DISPATCH = Path(__file__).resolve().parents[1]
ARGO = DISPATCH.parent / 'argocd'
sys.path[:0] = [str(DISPATCH), str(ARGO)]
import ci
import detect_changes
import release
import test_image_release as existing

SHA = 'a1b2c3d4' * 5


def receipt(*jobs, feedback=False, sha=SHA, manifests=()):
    present = {'infra/srcs/kubernetes/feedback/deployment.yaml'} if feedback else set()
    plan = detect_changes.plan([], detect_changes.load_rules(), full=True, present=present)
    plan.update(head=sha, base='b' * 40)
    if jobs:
        plan['ci']['builds'] = {job: plan['ci']['builds'][job] for job in jobs}
    plan['cd_candidates']['manifests'] = list(manifests)
    with patch.object(subprocess, 'check_output', return_value=sha), patch.object(detect_changes, 'detect', return_value=plan):
        prepared = ci.prepare(ci.ROOT, plan['base'], sha)
    return ci.candidate(prepared, {job: f'sha256:{n:064x}' for n, job in enumerate(prepared['tags'], 1)}, True)


def application(name, sha=SHA):
    app = yaml.safe_load(release.application_file(name).read_bytes())
    app['metadata']['resourceVersion'] = '21'
    app['status'] = {'sync': {'revision': sha, 'status': 'Synced'}, 'health': {'status': 'Healthy'}}
    return app


def persist_scope(case, candidate):
    import pending_cd
    root = Path(case.enterContext(tempfile.TemporaryDirectory()))
    case.enterContext(patch.object(pending_cd, 'CI_ROOT', root))
    pending_cd.success.update(root, 'ci', 1, pending_cd.success.published(candidate))
    return root


class ReleasePlan(unittest.TestCase):
    def test_gitops_plan_uses_only_main(self):
        candidate = dict(receipt(feedback=True), gitops_revision='b' * 40)
        persist_scope(self, candidate)
        with patch.dict(os.environ, CD_GITOPS_ENABLED='true'), \
                patch.object(release, 'application_file', side_effect=AssertionError('read dev registration')):
            plan = release.preview(release.build_plan(candidate, feedback=True,
                                                       profile='spark-nov-full', streams=True))
        apps = plan['applications']
        self.assertEqual(apps['frontend']['path'], 'apps/frontend')
        self.assertEqual(apps['spark-nov-full']['path'], 'apps/spark')
        self.assertEqual(apps['feedback-bronze-1216']['path'], 'apps/feedback')
        self.assertFalse(any('patches' in item for item in apps.values()))
        with self.assertRaisesRegex(ValueError, 'GitOps'):
            release.validate_live(plan, 'backend', application('backend'))
        with self.assertRaisesRegex(ValueError, 'GitOps'):
            existing.cd.candidate_image('backend', candidate)

    def test_gitops_registration_requires_reviewed_automation(self):
        apps = list(yaml.safe_load_all((ARGO/'gitops-main.yaml').read_bytes()))
        backend = next(app for app in apps if app['metadata']['name'] == 'backend')
        self.assertEqual(release.gitops_source(backend, 'backend'), 'apps/backend')
        for key, value in [('enabled', False), ('prune', True), ('selfHeal', True), ('allowEmpty', True)]:
            invalid = deepcopy(backend)
            invalid['spec']['syncPolicy']['automated'][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                release.gitops_source(invalid, 'backend')
        for change in [dict(syncPolicy={}), dict(sources=[backend['spec']['source']]),
                       dict(syncPolicy=dict(automated={}, syncOptions=['Replace=true'])),
                       dict(source=dict(backend['spec']['source'], targetRevision='dev')),
                       dict(source=dict(backend['spec']['source'], path='apps/frontend')),
                       dict(ignoreDifferences=[dict(kind='Deployment')])]:
            invalid = deepcopy(backend)
            invalid['spec'].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                release.gitops_source(invalid, 'backend')
        for docs in [apps[:-1], apps + [backend]]:
            with patch.object(release.yaml, 'safe_load_all', return_value=docs), self.assertRaises(ValueError):
                release.gitops_preview(dict(applications={}))

    def test_dev_automation_blocks_batch_and_single_patch(self):
        candidate = receipt('backend')
        plan = release.preview(release.build_plan(candidate, feedback=False))
        app = application('backend')
        release.validate_live(plan, 'backend', app)
        app['status']['operationState'] = {'phase': 'Running'}
        with self.assertRaisesRegex(ValueError, 'active operation'):
            release.validate_live(plan, 'backend', app)
        del app['status']['operationState']
        app['spec']['syncPolicy'] = {'automated': {'enabled': True, 'prune': True}}
        with self.assertRaisesRegex(ValueError, 'manual'):
            release.validate_live(plan, 'backend', app)
        with self.assertRaisesRegex(ValueError, 'manual'):
            existing.cd.application_patch(app, 'backend', candidate['images']['api']['image'])

    def test_gitops_mode_stops_single_image_before_ssh(self):
        candidate = receipt('backend')
        with patch.dict(os.environ, CD_GITOPS_ENABLED='true'):
            result, calls = existing.deploy('backend', candidate=candidate)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('Direct sync disabled', result.stderr)
        self.assertFalse(calls)

    def test_shared_image_exact_targets_and_holds(self):
        result = receipt()
        plan = release.preview(release.build_plan(result, feedback=False))
        apps = plan['applications']
        self.assertEqual(len(result['images']), 11)
        self.assertEqual({k for k, v in apps.items() if v['action'] == 'sync'}, set(release.ORDER) - release.PENDING - {'cloudflared', 'live-decision'})
        self.assertNotIn('feedback-bronze-1216', apps)
        self.assertEqual(apps['spark']['action'], 'hold-stream')
        self.assertEqual(apps['spark-nov-full']['action'], 'inactive-profile')
        for role, pair in [('api', ('backend',)), ('conversion-worker', ('conversion-request-worker',)), ('web', ('frontend', 'cart-worker'))]:
            self.assertEqual({apps[name]['images'][name] for name in pair}, {result['images'][role]['image']})
        self.assertEqual(set(apps['airflow']['images']), {'airflow-worker-release', 'airflow'})
        self.assertEqual(len(apps['airflow']['patches']), 2)
        self.assertEqual(release.current_worker(application('airflow')),
                         yaml.safe_load((release.K8S / 'airflow/worker-release.yaml').read_bytes())['data']['image'])
        self.assertEqual(set(release.build_plan(receipt('ml'), feedback=False)['applications']), {'airflow'})

    def test_optional_feedback_and_inactive_profile(self):
        result = receipt('spark', 'spark-decision', feedback=True)
        plan = release.build_plan(result, feedback=True, profile='spark-nov-full')
        apps = plan['applications']
        self.assertEqual(apps['spark']['action'], 'inactive-profile')
        self.assertEqual(apps['spark-nov-full']['action'], 'hold-stream')
        target = 'feedback-bronze-1216'
        self.assertEqual(apps[target]['images'][target], result['images']['spark-stream']['image'])
        self.assertEqual(apps[target]['action'], 'hold-stream')
        patch_ops = release.patches(target, apps[target], application(target))
        item = patch_ops[1]['value']['patches'][0]
        self.assertEqual(item['target'], {'kind': 'Deployment', 'name': target})
        self.assertEqual(json.loads(item['patch'])[0]['value'], 'feedback')
        with self.assertRaises(ValueError):
            release.validate_live(plan, target, application(target))
        with self.assertRaises(ValueError):
            release.build_plan(result, feedback=False)
        with self.assertRaises(ValueError):
            release.build_plan(receipt('spark'), feedback=True)

    def test_no_implicit_jobs_or_infrastructure_sync(self):
        candidate = receipt(manifests=['frontend', 'airflow-task-release', 'onprem', 'jenkins'])
        candidate['images'] = {}
        plan = release.preview(release.build_plan(candidate, feedback=False))
        self.assertEqual(plan['manual_manifests'], ['jenkins', 'onprem'])
        self.assertEqual(plan['applications']['airflow-task-release']['action'], 'needs-task-image')
        self.assertEqual(plan['applications']['frontend']['patches'], [])

    def test_invalid_digest_target_commit_or_repository(self):
        base = receipt('backend')
        for key, value in [('commit', 'f' * 40), ('schema', True), ('targets', ['backend', 'conversion-request-worker']),
                           ('targets', ['frontend', 'conversion-request-worker']),
                           ('image', 'other/repo:api-sha-a1b2c3d@sha256:' + 'a' * 64),
                           ('image', base['images']['api']['image'][:-1])]:
            data = deepcopy(base)
            (data if key in ('commit', 'schema') else data['images']['api'])[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                release.build_plan(data, feedback=False)

    def test_reject_mismatched_application_and_verify_after_sync(self):
        plan = release.preview(release.build_plan(receipt('airflow', 'ml'), feedback=False))
        app = application('airflow')
        ops = release.validate_live(plan, 'airflow', app)
        self.assertEqual(ops[0]['value'], '21')
        with self.assertRaises(ValueError):
            release.validate_live(plan, 'airflow', app, finished=True)
        app['spec']['source']['kustomize'] = ops[1]['value']
        release.validate_live(plan, 'airflow', app, finished=True)
        self.assertEqual(release.current_worker(app), plan['applications']['airflow']['images']['airflow-worker-release'])
        for path, value in [('status.sync.revision', '0' * 40), ('status.health.status', 'Degraded'),
                            ('spec.source.targetRevision', 'infra;#338'), ('spec.destination.namespace', 'kube-system'),
                            ('spec.syncPolicy.automated', {}), ('operation', {'sync': {}})]:
            changed = deepcopy(app)
            node = changed
            *steps, key = path.split('.')
            for step in steps:
                node = node[step]
            node[key] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                release.validate_live(plan, 'airflow', changed, finished=True)

    @unittest.skipUnless(shutil.which('kubectl'), 'requires local kubectl kustomize')
    def test_render_every_image_and_template_offline(self):
        feedback = (release.K8S / 'feedback/deployment.yaml').is_file()
        result = receipt(feedback=feedback)
        plan = release.preview(release.build_plan(result, feedback=feedback))
        for name, item in plan['applications'].items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                target = Path(temp) / item['path']
                shutil.copytree(release.K8S / item['path'], target)
                if name == 'spark-nov-full':
                    shutil.copytree(release.K8S / 'spark', Path(temp) / 'spark')
                path = target / 'kustomization.yaml'
                doc = yaml.safe_load(path.read_bytes())
                doc.setdefault('patches', []).extend(item['patches'])
                path.write_text(yaml.safe_dump(doc), encoding='utf8')
                rendered = subprocess.check_output(['kubectl', 'kustomize', str(target)],
                                                   env=dict(os.environ, KUBECONFIG=os.devnull))
                resources = {(x['kind'], x['metadata']['name']): x for x in yaml.safe_load_all(rendered)}
                if item['template_only']:
                    self.assertEqual(list(resources), [('ConfigMap', release.TEMPLATES[name])])
                    data = next(iter(resources.values()))['data']
                    if name == 'airflow-task-release':
                        expected = ci.task_release(result)['data']['daily-task.yaml']
                        self.assertEqual(yaml.safe_load(data['daily-task.yaml']), yaml.safe_load(expected))
                    else:
                        pod = yaml.safe_load(data['job.yaml'])['spec']['template']['spec']
                        for c in pod.get('initContainers', []) + pod['containers']:
                            self.assertEqual(c['image'], item['images'][name])
                    continue
                seen = set()
                for (kind, deployment), resource in resources.items():
                    if kind != 'Deployment':
                        continue
                    spec = resource['spec']['template']['spec']
                    for c in spec.get('initContainers', []) + spec['containers']:
                        if name == 'frontend' and c['name'] in ('nginx', 'envoy'):
                            original = yaml.safe_load((release.K8S / item['path'] / 'deployment.yaml').read_bytes())
                            original = original['spec']['template']['spec']
                            expected = next(item['image'] for item in original['containers']
                                            if item['name'] == c['name'])
                            self.assertEqual(c['image'], expected)
                            continue
                        self.assertEqual(c['image'], item['images'][name])
                        seen.add(deployment)
                        if name in release.EXECUTOR:
                            var = release.EXECUTOR[name][1]
                            self.assertEqual([v['value'] for v in c['env'] if v['name'] == var], [c['image']])
                self.assertTrue(seen)
                if name == 'redis-consumer':
                    self.assertEqual(seen, {'redis-consumer', 'redis-recovery-watcher'})
                if name == 'airflow':
                    template = resources['ConfigMap', 'airflow-executor']['data']['pod_template_file.yaml']
                    self.assertEqual(yaml.safe_load(template)['spec']['containers'][0]['image'],
                                     item['images']['airflow-worker-release'])


# Reuse the legacy SSH replacement. PATH is empty inside the simulated server.
BATCH_REMOTE = existing.REMOTE.split('argocd() {', 1)[0].replace('case "$*" in', '''
    case "$*" in
        '30s kubectl -n default get configmap airflow-worker-release -o json')
            read -r worker < worker.json
            echo "$worker"
            return ;;
''', 1) + r"""
argocd() {
    printf '%s %s %s\n' "$1" "$2" "$3" >> trace
    case "$2" in
        get)
            [ "$4" = --refresh ] || return 90
            if [ -f "$3-done" ]; then
                read -r body < "$3-after"
            else
                read -r body < "$3-before"
            fi
            printf '%s\n' "$body" ;;
        patch)
            [ "$TEST_PATCH" = 0 ] || return 1
            printf '%s\n' "$7" > "$3-patch" ;;
        sync)
            [ "$4" = --revision ] && [ "$5" = "$TEST_SHA" ] || return 91
            echo ok > "$3-done" ;;
        wait)
            [ "$4 $5 $6" = '--operation --sync --health' ] || return 92 ;;
        *) return 99 ;;
    esac
}
"""


class BatchSync(unittest.TestCase):
    def run_batch(self, *jobs, stale=None, fail_patch=False, disabled=False, busy=False, mismatch=False):
        shell = str(Path(os.environ['ProgramFiles']) / 'Git/bin/bash.exe') if os.name == 'nt' else shutil.which('sh')
        sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=release.ROOT, text=True).strip()
        feedback = (release.K8S / 'feedback/deployment.yaml').is_file()
        candidate = receipt(*jobs, sha=sha, feedback=feedback)
        plan = release.preview(release.build_plan(candidate, feedback=feedback))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def write(filename, value):
                (root / filename).write_bytes((json.dumps(value) + '\n').encode())

            write('candidate.json', candidate)
            worker = yaml.safe_load((release.K8S / 'airflow/worker-release.yaml').read_bytes())
            if mismatch:
                worker['data']['gitCommit'] = '0' * 40
            write('worker.json', worker)
            for i, state in enumerate(['IDLE', 'BUSY' if busy else 'IDLE']):
                (root / f'state-{i}').write_bytes((state + '\n').encode())
            expected = {}
            for name, item in plan['applications'].items():
                if item['action'] != 'sync':
                    continue
                app = application(name, sha)
                expected[name] = release.patches(name, item, app)
                if stale == name:
                    app['status']['sync']['revision'] = '0' * 40
                write(name + '-before', app)
                app['spec']['source']['kustomize'] = {'patches': item['patches']}
                write(name + '-after', app)
            result = subprocess.run(
                [shell, '-c', existing.STUB, (ARGO / 'deploy-image.sh').as_posix(), '--release', 'candidate.json'],
                cwd=root, env=dict(os.environ, TEST_PYTHON=Path(sys.executable).as_posix(),
                                   TEST_SHELL=Path(shell).as_posix(), TEST_REMOTE=BATCH_REMOTE, TEST_LOCK='0',
                                   TEST_PATCH=str(int(fail_patch)), TEST_SHA=sha, ML_RELEASE_RETRIES='0',
                                   CD_APPLY_ENABLED='false' if disabled else 'true', CD_STREAM_ENABLED='false',
                                   ARGO_SSH_USER='fixture', ARGO_SSH_KEY='unused', ARGO_SSH_HOST_KEYS='unused'),
                capture_output=True, text=True, timeout=90)
            trace = root / 'trace'
            if result.returncode == 0:
                for name, ops in expected.items():
                    if ops:
                        self.assertEqual(json.loads((root / (name + '-patch')).read_bytes()), ops)
            return result, trace.read_text().splitlines() if trace.exists() else []

    def test_batch_pins_both_web_targets(self):
        result, calls = self.run_batch('frontend')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ['app get frontend', 'app get cart-worker'] +
                         [f'app {verb} {name}' for name in ['frontend', 'cart-worker']
                          for verb in ['patch', 'sync', 'wait', 'get']])

    def test_stale_second_target_and_failed_patch(self):
        result, calls = self.run_batch('backend', 'conversion-worker', stale='conversion-request-worker')
        self.assertIn('unexpected dev revision', result.stderr)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, ['app get backend', 'app get conversion-request-worker'])
        result, calls = self.run_batch('frontend', fail_patch=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, ['app get frontend', 'app get cart-worker', 'app patch frontend'])

    def test_disabled_or_held_never_calls_ssh(self):
        result, calls = self.run_batch('backend', disabled=True)
        self.assertEqual((result.returncode, calls), (2, []))
        result, calls = self.run_batch('spark', 'spark-decision')
        self.assertEqual((result.returncode, calls), (0, []), result.stderr)

    def test_control_and_training_single_guarded_sync(self):
        result, calls = self.run_batch('airflow', 'ml')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ['probe IDLE', 'app get airflow', 'lock', 'probe IDLE',
                                 'app patch airflow', 'app sync airflow', 'app wait airflow', 'ready',
                                 'app get airflow'])
        result, calls = self.run_batch('ml', busy=True)
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertNotIn('app patch airflow', calls)
        result, calls = self.run_batch('airflow', mismatch=True)
        self.assertIn('control-only sync', result.stderr)
        self.assertNotIn('app patch airflow', calls)
