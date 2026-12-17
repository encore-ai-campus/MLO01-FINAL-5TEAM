"""Dispatcher candidate -> Argo CD patch -> local manifests, with no SSH or registry."""
from copy import deepcopy
import json
import os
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


# Source the actual script with a shell function in place of SSH. Never evaluate the command.
STUB = """
ssh() {
    for command do :; done
    printf '%s\\n' "$command" >> trace
    case "$command" in
        'argocd app get '*) cat app.json ;;
        'argocd app patch '*) return 0 ;;
        *) exit 99 ;;
    esac
}
python3() { "$TEST_PYTHON" "$@"; }
. "$0"
"""


def deploy(name, *arguments, candidate=None, app=None):
    shell = str(Path(os.environ['ProgramFiles']) / 'Git/bin/bash.exe') if os.name == 'nt' else 'sh'
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for script in ('deploy-image.sh', 'image_release.py'):
            shutil.copyfile(ARGO / script, root / script)
        (root / 'app.json').write_text(json.dumps(app or application(name)), encoding='utf8')
        if candidate is not None:
            (root / 'candidate.json').write_text(json.dumps(candidate), encoding='utf8')
            arguments = ('--candidate', 'candidate.json')
        result = subprocess.run(
            [shell, '-c', STUB, './deploy-image.sh', name, *arguments], cwd=root,
            env=dict(os.environ, TEST_PYTHON=Path(sys.executable).as_posix(),
                     ARGO_SSH_USER='fixture', ARGO_SSH_KEY='unused', ARGO_SSH_HOST_KEYS='unused'),
            capture_output=True, text=True)
        log = root / 'trace'
        return result, log.read_text().splitlines() if log.exists() else []


class ReleaseTests(unittest.TestCase):
    def test_both_interfaces_pass_the_same_pinned_image(self):
        candidate = receipt()
        for name, role in APPS.items():
            with self.subTest(name=name):
                image = candidate['images'][role]['image']
                result, calls = deploy(name, candidate=candidate)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls[0], f'argocd app get {name} -o json')
                args = shlex.split(calls[1])
                self.assertEqual(args[:7], ['argocd', 'app', 'patch', name, '--type', 'json', '--patch'])
                self.assertEqual(args[8:], ['&&', 'argocd', 'app', 'sync', name])
                ops = json.loads(args[7])
                self.assertEqual(ops[0], {'op': 'test', 'path': '/metadata/resourceVersion', 'value': '38'})
                self.assertIn(image, args[7])
                result, direct = deploy(name, image)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(direct, calls)
                if name == 'airflow':
                    self.assertEqual(release_patch(application(name), image), ops)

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
                for file in src.glob('*.yaml'):
                    shutil.copyfile(file, root / file.name)
                if name == 'airflow':
                    shutil.copytree(src / 'dags', root / 'dags')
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
