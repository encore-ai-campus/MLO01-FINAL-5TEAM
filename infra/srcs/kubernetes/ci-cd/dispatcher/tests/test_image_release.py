"""Dispatcher candidate -> Argo CD patch -> local manifests, with no SSH or registry."""
from copy import deepcopy
import json
import os
import sqlite3
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

HERE = Path(__file__).resolve().parents[1]
ARGO = HERE.parent / 'argocd'
sys.path[:0] = [str(HERE), str(ARGO)]
import ci
import detect_changes
import image_release as cd
import retraining_guard as guard
from airflow_release import release_patch

HEAD = '1234567890abcdef' * 2 + '12345678'
APPS = {'frontend': 'web', 'backend': 'api', 'airflow': 'ml-train'}


def receipt():
    # Only Git history and registry receipts are fixtures. Use CI's real selection and tags.
    plan = detect_changes.plan(['web/store/views.py', 'web/recommendation_api/main.py',
                                'ml/rec_model/ranking_training.py'], detect_changes.load_rules())
    plan.update(head=HEAD, base='b' * 40)
    with patch.object(subprocess, 'check_output', return_value=HEAD), \
            patch.object(detect_changes, 'detect', return_value=plan):
        prepared = ci.prepare(ci.ROOT, plan['base'], HEAD)
    digests = {job: 'sha256:' + digit * 64 for job, digit in
               [('frontend', 'a'), ('backend', 'b'), ('ml', 'c')]}
    return ci.candidate(prepared, digests, True)


def application(name):
    app = yaml.safe_load((ARGO / 'apps' / (name + '.yaml')).read_bytes())
    app['metadata']['resourceVersion'] = '38'
    return app


# Execute the real remote shell conditions in a temporary directory. No external
# commands are on PATH there, even if the script were to misspell one of the fakes.
REMOTE = r"""
cat() { while IFS= read -r line; do printf '%s\n' "$line"; done; }
timeout() {
    case "$*" in
        '30s kubectl -n default exec -i deployment/airflow -c scheduler -- python -B -') ;;
        '30s kubectl -n default exec -i deployment/airflow -c scheduler -- python -B - begin '*)
            echo "${15}" > owner ;;
        '210s kubectl -n default exec -i deployment/airflow -c scheduler -- python -B - finish '*)
            read -r owner < owner
            [ "$owner" = "${15}" ] || exit 91
            echo ready >> trace
            echo READY
            return ;;
        *) exit 92 ;;
    esac
    read -r first || exit 93
    case "$first" in *Airflow*metadata*) ;; *) exit 94 ;; esac
    index=0
    if [ -f index ]; then read -r index < index; fi
    read -r state < "state-$index" || exit 95
    echo $((index + 1)) > index
    echo "probe $state" >> trace
    case "$state" in FAIL) echo IDLE; return 1 ;; EMPTY) return 0 ;; *) echo "$state" ;; esac
}
flock() {
    [ "$*" = '-n -E 75 9' ] || exit 96
    echo lock >> trace
    return "$TEST_LOCK"
}
argocd() {
    case "$*" in
        'app get '*) echo "argocd $*" >> trace; read -r app < app.json; echo "$app" ;;
        'app patch '*)
            printf 'argocd' >> trace
            for arg do printf " '%s'" "$arg" >> trace; done
            echo >> trace
            return "$TEST_PATCH" ;;
        'app sync '*) echo "argocd $*" >> trace ;;
        *) exit 97 ;;
    esac
}
"""

STUB = """
ssh() {
    for command do :; done
    HOME="$PWD" PATH='' "$TEST_SHELL" -c "$TEST_REMOTE
$command"
}
sleep() { echo "wait $1" >> trace; }
export CD_RECORD="$PWD"
# Each test runs in its own temporary cwd. Keep mktemp paths relative so
# native Windows Python can open them even without Git Bash path conversion.
export TMPDIR=.
python3() {
    case "$2" in */rollout.py) return 0 ;; esac
    "$TEST_PYTHON" "$@"
}
. "$0"
"""


def deploy(name, *arguments, candidate=None, app=None, states=('IDLE', 'IDLE'),
           retries=0, lock=0, patch_status=0):
    shell = str(Path(os.environ['ProgramFiles']) / 'Git/bin/bash.exe') if os.name == 'nt' else shutil.which('sh')
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for script in ('deploy-image.sh', 'image_release.py', 'airflow_policy.py', 'retraining_guard.py'):
            shutil.copyfile(ARGO / script, root / script)
        (root / 'app.json').write_text(json.dumps(app or application(name)) + '\n', encoding='utf8', newline='\n')
        for index, state in enumerate(states):
            (root / f'state-{index}').write_text(state + '\n', encoding='utf8', newline='\n')
        if candidate is not None:
            (root / 'candidate.json').write_text(json.dumps(candidate), encoding='utf8')
            arguments = ('--candidate', 'candidate.json')
        result = subprocess.run(
            [shell, '-c', STUB, './deploy-image.sh', name, *arguments], cwd=root,
            env=dict(os.environ, TEST_PYTHON=Path(sys.executable).as_posix(),
                     TEST_SHELL=Path(shell).as_posix(), TEST_REMOTE=REMOTE,
                     TEST_LOCK=str(lock), TEST_PATCH=str(patch_status), ML_RELEASE_RETRIES=str(retries),
                     ARGO_SSH_USER='fixture', ARGO_SSH_KEY='unused', ARGO_SSH_HOST_KEYS='unused'),
            capture_output=True, text=True)
        log = root / 'trace'
        return result, log.read_text().splitlines() if log.exists() else []


class TrainingStatusTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE dag (dag_id TEXT, is_stale INTEGER, has_import_errors INTEGER);
            CREATE TABLE dag_run (dag_id TEXT, state TEXT);
            CREATE TABLE task_instance (dag_id TEXT, task_id TEXT, state TEXT);
            INSERT INTO dag VALUES ('common_model_retraining', 0, 0);
            INSERT INTO dag_run VALUES ('common_model_retraining', 'success'),
                                       ('common_model_retraining', 'failed'),
                                       ('replay_automation', 'running');
            INSERT INTO task_instance VALUES ('replay_automation', 'close_day', 'running'),
                                             ('replay_automation', 'trigger_training', NULL);
        """)

    def test_finished_runs_and_unrelated_work_are_safe(self):
        self.db.execute('PRAGMA query_only = ON')
        self.assertEqual(guard.status(self.db), 'IDLE')

    def test_active_or_unrecognized_runs_without_any_worker_pods(self):
        for state in ('queued', 'running', 'unknown', None):
            with self.subTest(state=state):
                self.db.execute("INSERT INTO dag_run VALUES ('common_model_retraining', ?)", (state,))
                self.assertEqual(guard.status(self.db), 'BUSY')
                self.db.rollback()

    def test_performance_intake_blocks_release_until_handoff_finishes(self):
        dag = 'performance_decline_retraining'
        self.db.execute("INSERT INTO dag VALUES (?, 0, 0)", (dag,))
        self.db.commit()
        self.db.execute("INSERT INTO task_instance VALUES (?, 'forward_validated_request', NULL)", (dag,))
        self.assertEqual(guard.status(self.db), 'BUSY')
        self.db.rollback()
        for state in ('queued', 'running', 'unknown', None):
            with self.subTest(state=state):
                self.db.execute('INSERT INTO dag_run VALUES (?, ?)', (dag, state))
                self.assertEqual(guard.status(self.db), 'BUSY')
                self.db.rollback()
        self.db.execute("INSERT INTO dag_run VALUES (?, 'success')", (dag,))
        self.db.execute("INSERT INTO task_instance VALUES (?, 'forward_validated_request', 'success')", (dag,))
        self.assertEqual(guard.status(self.db), 'IDLE')
        self.db.execute("INSERT INTO dag_run VALUES ('common_model_retraining', 'queued')")
        self.assertEqual(guard.status(self.db), 'BUSY')
        self.db.rollback()
        self.db.execute("UPDATE dag SET has_import_errors=1 WHERE dag_id=?", (dag,))
        with self.assertRaises(ValueError):
            guard.status(self.db)

    def test_performance_gate_releases_marker_on_busy_and_allows_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = Path(directory) / '.ml-image-release'
            with patch.object(guard, 'GATE', gate), patch.object(guard, 'DAGS', HERE.parents[1] / 'airflow/dags'), \
                    patch.object(guard, 'main', side_effect=lambda: guard.status(self.db)):
                self.db.execute("INSERT INTO dag_run VALUES ('performance_decline_retraining', 'running')")
                self.assertEqual(guard.begin('image'), 'BUSY')
                self.assertFalse(gate.exists())
                self.db.execute("UPDATE dag_run SET state='failed' WHERE dag_id='performance_decline_retraining'")
                self.assertEqual(guard.begin('image'), 'IDLE')
                self.assertEqual(gate.read_text(), 'image')

    def test_outstanding_work_or_pending_replay_trigger(self):
        for dag, task in [('common_model_retraining', 'rec_model.apply'), ('replay_automation', 'trigger_training'),
                          ('replay_automation', 'export_retraining'), ('replay_automation', 'refresh_materials'),
                          ('performance_decline_retraining', 'forward_validated_request')]:
            for state in ('scheduled', 'queued', 'running', 'up_for_retry', 'deferred', 'up_for_reschedule'):
                with self.subTest(task=task, state=state):
                    self.db.execute('INSERT INTO task_instance VALUES (?, ?, ?)', (dag, task, state))
                    self.assertEqual(guard.status(self.db), 'BUSY')
                    self.db.rollback()

    def test_missing_duplicate_stale_or_unparseable_dag_is_not_idle(self):
        for change in ('DELETE FROM dag', 'INSERT INTO dag SELECT * FROM dag',
                       'UPDATE dag SET is_stale=1', 'UPDATE dag SET has_import_errors=1',
                       'UPDATE dag SET has_import_errors=NULL'):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.db.execute(change)
                guard.status(self.db)
            self.db.rollback()


    def test_gate_holds_until_scheduler_sees_image_and_commit(self):
        image = receipt()['images']['ml-train']['image']
        with tempfile.TemporaryDirectory() as directory:
            gate = Path(directory) / '.ml-image-release'
            template = Path(directory) / 'pod.yaml'
            with patch.object(guard, 'GATE', gate), patch.object(guard, 'TEMPLATE', template), \
                    patch.object(guard, 'DAGS', HERE.parents[1] / 'airflow/dags'), \
                    patch.object(guard, 'main', return_value='IDLE'), patch.object(guard.time, 'sleep'):
                self.assertEqual(guard.begin(image), 'IDLE')
                self.assertEqual(gate.read_text(), image)
                with self.assertRaises(FileExistsError):
                    guard.begin('other')
                with self.assertRaises(ValueError):
                    guard.finish('other')
                container = {'name': 'base', 'image': image,
                             'env': [{'name': 'ML_TRAINING_GIT_COMMIT', 'value': 'old'}]}
                template.write_text(json.dumps({'spec': {'containers': [container]}}))
                with self.assertRaises(TimeoutError):
                    guard.finish(image)
                self.assertTrue(gate.exists())
                container['env'][0]['value'] = HEAD
                template.write_text(json.dumps({'spec': {'containers': [container]}}))
                self.assertEqual(guard.finish(image), 'READY')
                self.assertFalse(gate.exists())

    def test_gate_only_stays_closed_for_an_admitted_release(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = Path(directory) / '.ml-image-release'
            with patch.object(guard, 'GATE', gate), patch.object(guard, 'DAGS', HERE.parents[1] / 'airflow/dags'):
                with patch.object(guard, 'main', return_value='BUSY'):
                    self.assertEqual(guard.begin('image'), 'BUSY')
                self.assertFalse(gate.exists())
                with patch.object(guard, 'main', side_effect=RuntimeError):
                    with self.assertRaises(RuntimeError):
                        guard.begin('image')
                self.assertFalse(gate.exists())
                with patch.object(guard, 'DAGS', gate.parent), self.assertRaises(FileNotFoundError):
                    guard.begin('image')
                self.assertFalse(gate.exists())


class ReleaseTests(unittest.TestCase):
    def test_both_interfaces_pass_the_same_pinned_image(self):
        candidate = receipt()
        for name, role in APPS.items():
            with self.subTest(name=name):
                image = candidate['images'][role]['image']
                result, calls = deploy(name, candidate=candidate)
                self.assertEqual(result.returncode, 0, result.stderr)
                expected = [f'argocd app get {name} -o json']
                if name == 'airflow':
                    expected = ['probe IDLE', *expected, 'lock', 'probe IDLE']
                    self.assertEqual(calls[-1], 'ready')
                actions = calls[:-1] if name == 'airflow' else calls
                self.assertEqual(actions[:-2], expected)
                args = shlex.split(actions[-2])
                self.assertEqual(args[:7], ['argocd', 'app', 'patch', name, '--type', 'json', '--patch'])
                self.assertEqual(len(args), 8)
                self.assertEqual(actions[-1], f'argocd app sync {name}')
                ops = json.loads(args[7])
                self.assertEqual(ops[0], {'op': 'test', 'path': '/metadata/resourceVersion', 'value': '38'})
                self.assertIn(image, args[7])
                result, direct = deploy(name, image)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(direct, calls)
                if name == 'airflow':
                    self.assertEqual(release_patch(application(name), image), ops)

    def test_active_training_expires_without_writes_or_waits_for_idle(self):
        candidate = receipt()
        result, calls = deploy('airflow', candidate=candidate, states=('BUSY', 'BUSY'), retries=1)
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(calls, ['probe BUSY', 'wait 30', 'probe BUSY'])
        result, calls = deploy('airflow', candidate=candidate, states=('BUSY', 'IDLE', 'IDLE'), retries=1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[:5], ['probe BUSY', 'wait 30', 'probe IDLE', 'argocd app get airflow -o json', 'lock'])
        self.assertEqual(calls[5], 'probe IDLE')
        self.assertIn(candidate['images']['ml-train']['image'], calls[6])
        self.assertEqual(calls[7:], ['argocd app sync airflow', 'ready'])

    def test_training_started_during_planning_or_metadata_failed(self):
        candidate = receipt()
        for states in [('IDLE', 'BUSY'), ('FAIL',), ('EMPTY',), ('UNKNOWN',),
                       ('IDLE', 'FAIL'), ('IDLE', 'EMPTY'), ('IDLE', 'UNKNOWN')]:
            with self.subTest(states=states):
                result, calls = deploy('airflow', candidate['images']['ml-train']['image'], states=states)
                self.assertEqual(result.returncode, 75 if 'BUSY' in states else 1, result.stderr)
                self.assertNotIn('patch', str(calls))
                self.assertNotIn('sync', str(calls))

    def test_conflicts_and_invalid_wait_do_not_sync(self):
        candidate = receipt()
        for options, code in [({'lock': 75}, 75), ({'patch_status': 3}, 3), ({'retries': '-1'}, 2)]:
            with self.subTest(options=options):
                result, calls = deploy('airflow', candidate=candidate, **options)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertNotIn('sync', str(calls))
                self.assertEqual('patch' in str(calls), 'patch_status' in options)
        app = application('airflow')
        app['spec']['destination']['namespace'] = 'other'
        with self.assertRaises(ValueError):
            cd.application_patch(app, 'airflow', candidate['images']['ml-train']['image'])

    def test_bad_image_or_receipt_fails_before_ssh(self):
        candidate = receipt()
        image = candidate['images']['web']['image']
        tag = image.split('@')[0]
        for value in (tag, image[:-1], image + '1', image + '\n', image + "'",
                      image.replace('sha256:', 'sha512:'), image.replace(ci.REPO, 'other/private'),
                      image.replace(HEAD[:7], HEAD), candidate['images']['api']['image']):
            with self.assertRaises(ValueError):
                cd.image_commit('frontend', value)
        for name, role in APPS.items():
            wrong = deepcopy(candidate)
            wrong['commit'] = 'a' * 40
            result, calls = deploy(name, candidate=wrong)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(calls, [])
            with self.assertRaises(ValueError):
                cd.image_commit(name, candidate['images'][role]['image'].split('@')[0])
        candidate['images']['web']['targets'] = ['cart-worker']
        result, calls = deploy('frontend', candidate=candidate)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])

    def test_ml_policy_conflicts_stop_before_lock_patch_and_sync(self):
        for key in ('ML_REQUIRE_CUTOFF_MANIFESTS', 'ML_SHARED_QUALITY_CHECKER_ROOT'):
            app = application('airflow')
            app['spec']['ignoreDifferences'][1]['jsonPointers'].append('/data/' + key)
            result, calls = deploy('airflow', candidate=receipt(), app=app)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('ignoreDifferences', result.stderr)
            self.assertEqual(calls, ['probe IDLE', 'argocd app get airflow -o json'])

    def test_block_old_application_overrides_without_removing_them(self):
        for name, path in [('airflow-config', '/data/ML_TRAINING_GIT_COMMIT'),
                           ('airflow-training', '/data/ML_REQUIRE_CUTOFF_MANIFESTS'),
                           ('airflow-training', '/data/ML_SHARED_QUALITY_CHECKER_ROOT'),
                           ('airflow-executor', '/data/pod_template_file.yaml'),
                           ('airflow-training', '/data'), ('airflow-.*', '/data')]:
            with self.subTest(name=name, path=path):
                app = application('airflow')
                override = {'target': {'kind': 'ConfigMap', 'name': name},
                            'patch': json.dumps([{'op': 'replace', 'path': path, 'value': 'not-logged'}])}
                app['spec']['source']['kustomize'] = {'patches': [override]}
                before = deepcopy(app)
                with self.assertRaises(cd.airflow_policy.PolicyError) as error:
                    cd.application_patch(app, 'airflow', receipt()['images']['ml-train']['image'])
                self.assertEqual(app, before)
                self.assertNotIn('not-logged', str(error.exception))

    def test_legacy_cutoff_override_never_reaches_sync(self):
        app = application('airflow')
        app['spec']['source']['kustomize'] = {'patches': [{
            'target': {'kind': 'ConfigMap', 'name': 'airflow-training'},
            'patch': '[{"op":"add","path":"/data/ML_REQUIRE_CUTOFF_MANIFESTS","value":"1"}]',
        }]}
        result, calls = deploy('airflow', candidate=receipt(), app=app)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ConfigMap patch', result.stderr)
        self.assertEqual(calls, ['probe IDLE', 'argocd app get airflow -o json'])

    def test_wrong_source_stops_before_patch(self):
        app = application('backend')
        app['spec']['source']['targetRevision'] = 'old'
        result, calls = deploy('backend', candidate=receipt(), app=app)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, ['argocd app get backend -o json'])

    def test_existing_patch_guard_and_legacy_override(self):
        candidate = receipt()
        for name, role in APPS.items():
            with self.subTest(name=name):
                app = application(name)
                image = candidate['images'][role]['image']
                config = cd.application_patch(app, name, image)[1]['value']
                app['spec']['source']['kustomize'] = config
                config['patches'].insert(0, {'target': {'name': 'other'}, 'patch': 'unrelated'})
                if name != 'airflow':
                    config['images'] = ['nginx:stable', image.split('@')[0]]
                ops = cd.application_patch(app, name, image)
                if name != 'airflow':
                    self.assertEqual(ops[1], {'op': 'remove', 'path': cd.BASE + '/images/1'})
                self.assertEqual(ops[-1]['path'], cd.BASE + '/patches/1/patch')
                self.assertNotIn('unrelated', str(ops))
                config['patches'].append(deepcopy(config['patches'][-1]))
                with self.assertRaises(ValueError):
                    cd.application_patch(app, name, image)
                config['patches'].pop()
                config['patches'][-1]['patch'] = '[{"op":"remove","path":"/other"}]'
                with self.assertRaises(ValueError):
                    cd.application_patch(app, name, image)

    @unittest.skipUnless(shutil.which('kubectl'), 'local kubectl kustomize is optional')
    def test_render_changes_only_selected_images_and_worker_commit(self):
        def render(root):
            raw = subprocess.check_output(['kubectl', 'kustomize', str(root)],
                                          env=dict(os.environ, KUBECONFIG=os.devnull))
            return {(doc['kind'], doc['metadata']['name']): doc for doc in yaml.safe_load_all(raw)}

        candidate = receipt()
        for name, role in APPS.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                src = HERE.parents[1] / name
                shutil.copytree(src, root, dirs_exist_ok=True)
                expected = render(root)
                image = candidate['images'][role]['image']
                ops = cd.application_patch(application(name), name, image)
                path = root / 'kustomization.yaml'
                config = yaml.safe_load(path.read_bytes())
                config.update(ops[1]['value'])
                path.write_text(yaml.safe_dump(config), encoding='utf8')
                actual = render(root)
                if name == 'airflow':
                    def data(key):
                        return expected['ConfigMap', key]['data']
                    data('airflow-worker-release').update(image=image, gitCommit=HEAD)
                    data('airflow-config')['ML_TRAINING_GIT_COMMIT'] = HEAD
                    key = 'pod_template_file.yaml'
                    base = yaml.safe_load(data('airflow-executor')[key])
                    container = base['spec']['containers'][0]
                    container['image'] = image
                    next(e for e in container['env'] if e['name'] == 'ML_TRAINING_GIT_COMMIT')['value'] = HEAD
                    data('airflow-executor')[key] = base
                    executor = actual['ConfigMap', 'airflow-executor']['data']
                    executor[key] = yaml.safe_load(executor[key])
                else:
                    pod = expected['Deployment', name]['spec']['template']['spec']
                    for container in pod.get('initContainers', []) + pod['containers']:
                        if container['name'] in ('copy-static', 'django', 'fastapi'):
                            container['image'] = image
                self.assertEqual(actual, expected)
