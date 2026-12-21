"""Exercise the dispatcher offline, including a stand-in for the Docker CLI."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import ci
from checks import validate_files

SHA = '1234567890' * 4
DIGEST = 'sha256:' + 'b' * 64


class PlanTools(unittest.TestCase):
    def test_all_control_files_are_bound_to_the_trusted_job_review(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(ci, 'ROOT', Path(folder)), \
                patch.dict(os.environ, CD_ARGOCD_REVIEWED_SHA256=''), \
                patch.object(sys, 'argv', ['ci.py', 'check-controls']):
            files = [ci.ROOT / name for name in ci.CONTROL_FILES]
            files[0].parent.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'Missing'):
                ci.main()
            for file in files:
                file.write_bytes(b'kind: fixture\n')
            with self.assertRaises(SystemExit) as held:
                ci.main()
            self.assertEqual(held.exception.code, 3)
            os.environ['CD_ARGOCD_REVIEWED_SHA256'] = ci.control_review(ci.ROOT)['sha256']
            for file in files:
                file.write_bytes(b'kind: fixture\r\n')
                ci.main()
                file.write_bytes(b'kind: changed\n')
                with self.assertRaises(SystemExit) as held:
                    ci.main()
                self.assertEqual(held.exception.code, 3)
                file.write_bytes(b'kind: fixture\n')

    def test_control_review_precedes_approval_and_gitops_write(self):
        cd = (HERE.parent / 'argocd/Jenkinsfile').read_text(encoding='utf8')
        self.assertLess(cd.index("pending + ' prepare'"), cd.index('ci.py check-controls'))
        self.assertLess(cd.index('ci.py check-controls'), cd.index('candidateReady = true'))
        self.assertLess(cd.index('candidateReady = true'), cd.index('discord_approval.py request'))
        self.assertLess(cd.index('discord_approval.py" verify'), cd.rindex('ci.py check-controls'))
        self.assertLess(cd.rindex('ci.py check-controls'), cd.index('withCredentials(bindings)'))
        config = (HERE.parent / 'argocd/config-review/Jenkinsfile').read_text(encoding='utf8')
        self.assertLess(config.index('ci.py check-controls'), config.index('team5-gitops-main-write'))


    def test_cutover_rejects_overrides_and_unsafe_policy(self):
        original = (ci.ROOT / ci.CONTROL_FILES[0]).read_bytes()
        with tempfile.TemporaryDirectory() as folder, patch.object(ci, 'ROOT', Path(folder)):
            entry = ci.ROOT / ci.CONTROL_FILES[0]
            entry.parent.mkdir(parents=True)
            entry.write_bytes(original)
            docs = list(yaml.safe_load_all(original))
            checkout = ci.ROOT / 'repo'
            mapping = checkout / 'migration/ownership/sources.yaml'
            mapping.parent.mkdir(parents=True)
            sources = {doc['metadata']['name']: doc['spec']['source']['path'] for doc in docs}
            mapping.write_bytes(yaml.safe_dump(dict(applications=sources)).encode())
            with self.assertRaisesRegex(ValueError, 'Kustomize'):
                ci.validate_cutover(checkout)
            for path in sources.values():
                (checkout / path).mkdir(parents=True)
                (checkout / path / 'kustomization.yaml').write_bytes(b'resources: []')
            self.assertEqual(ci.validate_cutover(checkout), sources)
            for before, after in [(b'targetRevision: main', b'targetRevision: dev'),
                                  (b'prune: false', b'prune: true'),
                                  (b'selfHeal: false', b'enabled: false'),
                                  (b'path: apps/frontend', b'path: apps/frontend\n    kustomize: {}'),
                                  (b'FailOnSharedResource=true', b'FailOnSharedResource=false')]:
                entry.write_bytes(original.replace(before, after, 1))
                with self.assertRaisesRegex(ValueError, 'Unsafe'):
                    ci.validate_cutover(checkout)


class Plans(unittest.TestCase):
    def add_layout(self, sources):
        for path in sources.values():
            (self.repo / path).mkdir(parents=True)
            (self.repo / path / 'kustomization.yaml').write_bytes(b'resources: []')
        self.git('add', 'apps', 'migration')

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.git('init', '-q')
        self.base = self.commit('README.md')

    def git(self, *args):
        return subprocess.check_output(['git', '-c', 'user.name=CI', '-c', 'user.email=ci@example.invalid',
                                        *args], cwd=self.repo, text=True).strip()

    def commit(self, *files):
        for name in files:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture\n', encoding='utf8')
        self.git('add', '--', *files)
        self.git('commit', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def test_gitops_sources(self):
        head = self.commit('infra/srcs/kubernetes/frontend/deployment.yaml')
        plan = ci.prepare(self.repo, self.base, head)
        sources = {doc['metadata']['name']: doc['spec']['source']['path']
                   for doc in yaml.safe_load_all((HERE.parent / 'argocd/gitops-main.yaml').read_bytes())}
        mapping = self.repo / 'migration/ownership/sources.yaml'
        mapping.parent.mkdir(parents=True)
        mapping.write_text(yaml.safe_dump(dict(applications=sources)), encoding='utf8')
        self.add_layout(sources)
        self.git('commit', '-qm', 'sources')
        self.git('remote', 'add', 'origin', 'https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps.git')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'pending'):
            ci.gitops_plan(plan, self.repo, {'manifests': ['frontend']})
        self.assertEqual(ci.gitops_plan(plan, self.repo), self.repo / 'apps')
        self.assertEqual(plan['gitops_revision'], self.git('rev-parse', 'HEAD'))
        self.assertEqual(plan['gitops_validation_only'], ['frontend'])
        self.assertEqual(plan['ci']['validate_manifests'], ['frontend'])
        self.assertEqual(ci.candidate(plan, {}, True)['manifests'], [])
        mapping.write_text('applications: {}', encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'clean'):
            ci.gitops_plan(plan, self.repo)
        self.git('commit', '-qam', 'wrong paths')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'mapping'):
            ci.gitops_plan(plan, self.repo)

    def test_gitops_mixed(self):
        import json
        from detect_changes import load_rules, plan as detect_plan
        rules = load_rules()
        directory = self.repo / 'migration/ownership'
        directory.mkdir(parents=True)
        sources = {doc['metadata']['name']: doc['spec']['source']['path']
                   for doc in yaml.safe_load_all((HERE.parent / 'argocd/gitops-main.yaml').read_bytes())}
        (directory / 'sources.yaml').write_text(yaml.safe_dump(dict(applications=sources)), encoding='utf8')
        self.add_layout(sources)
        self.git('commit', '-qm', 'fixture')
        self.git('remote', 'add', 'origin', 'https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps.git')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        head = self.git('rev-parse', 'HEAD')
        prefix = 'infra/srcs/kubernetes/'
        for path in ('frontend/deployment.yaml', 'backend/configmap.yaml', 'cloudflared/kustomization.yaml',
                     'airflow/components.yaml', 'redis-consumer/deployment.yaml'):
            with self.subTest(path=path):
                plan = detect_plan(['web/store/cart.py', prefix + path], rules)
                plan.update(head=head, base=self.base, tags={'frontend': f'{ci.REPO}:web-sha-{head[:7]}'})
                before = json.dumps(plan['ci'])
                ci.gitops_plan(plan, self.repo)
                self.assertEqual(json.dumps(plan['ci']), before)
                self.assertEqual(plan['gitops_validation_files'], {path.split('/')[0]: [prefix + path]})
                with tempfile.TemporaryDirectory() as tmp, patch.object(ci, 'OUT', Path(tmp)):
                    (ci.OUT / 'plan.json').write_text(json.dumps(plan), encoding='utf8')
                    (ci.OUT / 'frontend.digest').write_text(DIGEST, encoding='ascii')
                    with patch.object(sys, 'argv', ['ci.py', 'collect', '--publish', '--head', head]):
                        ci.main()
                    result = json.loads((ci.OUT / 'candidate.json').read_bytes())
                    self.assertEqual(result['gitops_revision'], head)
                    self.assertEqual(result['manifests'], [])
                    self.assertEqual(result['images'], {'web': dict(targets=['frontend', 'cart-worker'],
                                     image=plan['tags']['frontend'] + '@' + DIGEST)})
                plan['cd_candidates']['manifests'] = ['frontend']
                with self.assertRaisesRegex(ValueError, 'Unexpected'):
                    ci.candidate(plan, {'frontend': DIGEST}, True)
        for changes in ([], ['web/store/cart.py']):
            plan = detect_plan([*ci.CONTROL_FILES, *changes], rules)
            tags = {'frontend': f'{ci.REPO}:web-sha-{head[:7]}'} if changes else {}
            plan.update(head=head, base=self.base, tags=tags)
            ci.gitops_plan(plan, self.repo)
            self.assertEqual(plan['gitops_control_review']['changed'], sorted(ci.CONTROL_FILES))
            self.assertEqual(plan['ci']['validate_manifests'], ['argocd'])
            self.assertEqual(plan['gitops_manual_review'], [])
            result = ci.candidate(plan, dict.fromkeys(tags, DIGEST), True)
            self.assertEqual(result['manifests'], [])
            self.assertEqual(set(result['images']), {'web'} if changes else set())
            self.assertNotIn('gitops_control_review', result)
        for path in ('airflow/dags/example.py', 'ci-cd/jenkins.yaml', 'ci-cd/argocd/apps/backend.yaml'):
            plan = detect_plan(['web/store/cart.py', prefix + path, *ci.CONTROL_FILES], rules)
            plan['tags'] = {'frontend': 'web'}
            with self.assertRaisesRegex(ValueError, 'Separate'):
                ci.gitops_plan(plan, self.repo)
            plan = detect_plan([prefix + path], rules)
            plan['tags'] = {}
            ci.gitops_plan(plan, self.repo)
            self.assertTrue(plan['gitops_manual_review'])
            self.assertEqual(plan['cd_candidates']['manifests'], [])

    def test_gitops_pair(self):
        apps = self.repo / 'apps'
        with self.assertRaises(FileNotFoundError):
            ci.model_pair({'ml': 'new'}, apps=apps)
        for folder in ('airflow', 'backend'):
            (apps / folder).mkdir(parents=True)
        api = f'{ci.REPO}:api-sha-1111111@{DIGEST}'
        ml = f'{ci.REPO}:ml-train-sha-{SHA}@{DIGEST}'
        (apps / 'airflow/worker-release.yaml').write_text(
            yaml.safe_dump(dict(data=dict(gitCommit=SHA, image=ml))), encoding='utf8')
        spec = dict(containers=[dict(name='fastapi', image=api)])
        (apps / 'backend/deployment.yaml').write_text(
            yaml.safe_dump(dict(spec=dict(template=dict(spec=spec)))), encoding='utf8')
        self.assertEqual(ci.model_pair({'backend': 'new'}, apps=apps)['ml'], ml)
        self.assertEqual(ci.model_pair({'ml': 'new'}, apps=apps)['backend'], api)

    def test_multiple_merges_use_previous_success_and_keep_exact_targets(self):
        self.commit('web/store/views.py')
        head = self.commit('web/recommendation_api/main.py')
        plan = ci.prepare(self.repo, self.base, head)
        self.assertEqual(set(plan['tags']), {'frontend', 'backend'})
        release = ci.candidate(plan, dict.fromkeys(plan['tags'], DIGEST), True)
        self.assertEqual(release['commit'], head)
        self.assertEqual(release['images']['api']['targets'], ['backend'])
        self.assertEqual(release['images']['web']['image'], f'{ci.REPO}:web-sha-{head[:7]}@{DIGEST}')


    def test_carried_roles_are_built_again_on_a_new_commit_and_same_commit_receipts_are_reused(self):
        first = self.commit('web/recommendation_api/main.py',
                            'infra/srcs/kubernetes/frontend/deployment.yaml')
        head = self.commit('docs/next.md')
        carry = dict(commit=first, images={'api': ['backend']},
                     manifests=['frontend'], published={'api': f'{ci.REPO}:api-sha-{first[:7]}@{DIGEST}'})
        plan = ci.prepare(self.repo, first, head, carry=carry)
        self.assertEqual(plan['reused'], {})
        self.assertEqual(plan['ci']['builds'], {'backend': 'api'})
        self.assertEqual(plan['validate_carried_manifests'], ['infra/srcs/kubernetes/frontend/deployment.yaml'])
        release = ci.candidate(plan, {'backend': DIGEST}, True)
        self.assertEqual(release['commit'], head)
        self.assertEqual(release['manifests'], ['frontend'])
        self.assertEqual(release['images']['api']['image'], f'{ci.REPO}:api-sha-{head[:7]}@{DIGEST}')
        self.git('checkout', '--detach', first)
        same_head = ci.prepare(self.repo, first, first, carry=carry)
        self.assertEqual(same_head['reused'], {'backend': carry['published']['api']})
        bad = dict(carry, published={'api': release['images']['api']['image']})
        with self.assertRaisesRegex(ValueError, 'verified receipt'):
            ci.prepare(self.repo, first, first, carry=bad)

    def test_carried_optional_target_cannot_silently_disappear(self):
        carry = dict(commit=self.base, images={'spark-stream': ['spark', 'delta', 'feedback-bronze-1216']},
                     manifests=[], published={})
        with self.assertRaisesRegex(ValueError, 'Pending image targets'):
            ci.prepare(self.repo, self.base, self.base, carry=carry)

    def test_optional_feedback_follows_the_selected_commit_including_full_builds(self):
        path = 'infra/srcs/kubernetes/feedback/deployment.yaml'
        target = 'feedback-bronze-1216'
        first = self.commit('data-pipeline/data06/feedback.py')
        local_file = self.repo / path
        local_file.parent.mkdir(parents=True)
        local_file.write_text('untracked', encoding='utf8')
        for full in (False, True):
            plan = ci.prepare(self.repo, self.base, first, full=full)
            self.assertEqual(plan['cd_candidates']['images']['spark-stream'], ['spark', 'delta'])

        merged = self.commit(path, 'infra/srcs/kubernetes/feedback/kustomization.yaml')
        config_only = ci.prepare(self.repo, first, merged)
        self.assertEqual(config_only['ci'], {'checks': ['spark'], 'builds': {},
                                            'validate_manifests': [target]})
        self.assertEqual(ci.candidate(config_only, {}, True)['manifests'], [target])

        next_head = self.commit('data-pipeline/data06/feedback_storage.py')
        # The committed tree is authoritative even with local files missing.
        local_file.unlink()
        for full in (False, True):
            plan = ci.prepare(self.repo, merged, next_head, full=full)
            result = ci.candidate(plan, dict.fromkeys(plan['tags'], DIGEST), True)
            self.assertEqual(result['images']['spark-stream'], {
                'image': f'{ci.REPO}:spark-stream-sha-{next_head[:7]}@{DIGEST}',
                'targets': ['spark', 'delta', target],
            })
            self.assertNotIn(target, plan['ci']['builds'])
            self.assertEqual(result['manifests'], [])

        self.git('add', '-u', '--', path)
        deleted = self.commit('data-pipeline/data06/stream.py')
        plan = ci.prepare(self.repo, next_head, deleted)
        self.assertEqual(plan['cd_candidates']['images']['spark-stream'], ['spark', 'delta'])
        self.assertNotIn(target, plan['cd_candidates']['manifests'])

    def test_missing_baseline_or_unknown_file_never_publishes(self):
        head = self.commit('unmapped/new.py')
        for base in (None, self.base):
            plan = ci.prepare(self.repo, base, head, full=True)
            self.assertEqual(set(plan['tags']), ci.PIPELINES)
            self.assertTrue(plan['review_required'])
            with self.assertRaises(ValueError):
                ci.candidate(plan, dict.fromkeys(plan['tags'], DIGEST), True)

    def test_daily_controller_has_its_own_image_and_minimal_pod(self):
        head = self.commit('mlops/replay_daily.py')
        plan = ci.prepare(self.repo, self.base, head)
        self.assertEqual(plan['ci']['builds'], {'airflow-task': 'airflow-task'})
        result = ci.candidate(plan, {'airflow-task': DIGEST}, True)
        release = ci.task_release(result)
        self.assertEqual(release['metadata'], {'name': 'airflow-task-release', 'namespace': 'default'})
        spec = yaml.safe_load(release['data']['daily-task.yaml'])['spec']
        base, = spec['containers']
        self.assertEqual(base['name'], 'base')
        self.assertEqual(base['image'], f'{ci.REPO}:airflow-task-sha-{head[:7]}@{DIGEST}')
        self.assertFalse(spec['automountServiceAccountToken'])
        self.assertNotIn('envFrom', base)
        self.assertNotIn('ML_TRAINING_GIT_COMMIT', str(spec))
        self.assertNotIn('recommendation-token', str(spec))
        self.assertNotIn('REC_POSTGRES_DSN', str(spec))
        mounts = {v['name']: v for v in spec['volumes']}
        self.assertEqual(mounts['dags']['configMap']['items'],
                         [{'key': 'replay_automation.py', 'path': 'replay_automation.py'}])
        configs = yaml.safe_load_all((HERE.parents[1] / 'airflow/components.yaml').read_bytes())
        objects = {o['metadata']['name']: o for o in configs if o['kind'] in {'ConfigMap', 'Deployment'}}
        for env in base['env']:
            ref = env['valueFrom'].get('configMapKeyRef')
            if ref:
                self.assertIn(ref['key'], objects[ref['name']]['data'])
        volumes = objects['airflow']['spec']['template']['spec']['volumes']
        executor, = [v for v in volumes if v['name'] == 'executor']
        ml, daily = [s['configMap'] for s in executor['projected']['sources']]
        self.assertEqual(ml['name'], 'airflow-executor')
        self.assertEqual(daily['name'], release['metadata']['name'])
        self.assertEqual(daily['items'], [{'key': 'daily-task.yaml', 'path': 'daily-task.yaml'}])
        entry = result['images']['airflow-task']
        for wrong in [base['image'].replace('airflow-task-', 'ml-train-'),
                      base['image'].split('@')[0], base['image'][:-1]]:
            with patch.dict(entry, image=wrong), self.assertRaises(ValueError):
                ci.task_release(result)
        with patch.dict(entry, targets=['airflow-worker-release']), self.assertRaises(ValueError):
            ci.task_release(result)

    def test_replay_clock_is_shared_but_training_and_daily_logic_are_not(self):
        head = self.commit('mlops/replay_clock.py')
        plan = ci.prepare(self.repo, self.base, head)
        self.assertEqual(set(plan['tags']), {'airflow-task', 'ml'})
        self.assertEqual(plan['cd_candidates']['images'], {
            'airflow-task': ['airflow-task-release'], 'ml-train': ['airflow-worker-release']})
        next_head = self.commit('mlops/replay_training.py')
        self.assertEqual(set(ci.prepare(self.repo, head, next_head)['tags']), {'ml'})

    def test_full_build_and_shared_ml_tag(self):
        plan = ci.prepare(self.repo, self.base, self.base, full=True)
        self.assertEqual(len(plan['tags']), 11)
        self.assertEqual(plan['tags']['ml'], f'{ci.REPO}:ml-train-sha-{self.base}')
        self.assertEqual(plan['cd_candidates']['images']['data06'], ['redis-consumer', 'replay'])

    def test_docs_tests_and_yaml_do_not_build_or_use_credentials(self):
        head = self.commit('guide.md', 'web/store/test_shop.py', 'infra/srcs/kubernetes/backend/deployment.yaml')
        plan = ci.prepare(self.repo, self.base, head)
        self.assertEqual(plan['tags'], {})
        self.assertEqual(plan['ci']['checks'], ['frontend'])
        self.assertEqual(ci.candidate(plan, {}, True)['manifests'], ['backend'])

    def test_wrong_checkout_incomplete_or_malformed_receipts_block_release(self):
        head = self.commit('web/store/cart.py')
        with self.assertRaises(ValueError):
            ci.prepare(self.repo, self.base, self.base)
        plan = ci.prepare(self.repo, self.base, head)
        for receipts in ({}, {'frontend': 'bad'}, {'ml': DIGEST}):
            with self.assertRaises(ValueError):
                ci.candidate(plan, receipts, True)
        with self.assertRaises(ValueError):
            ci.candidate(plan, {'frontend': DIGEST}, False)

    def test_reject_invalid_manifest(self):
        bad = self.repo / 'invalid.yaml'
        bad.write_text('invalid: [', encoding='utf8')
        with self.assertRaises(yaml.YAMLError):
            validate_files([str(bad)])

    def test_cd_jobs_bind_registered_ssh_credentials(self):
        bindings = (
            "sshUserPrivateKey(credentialsId: 'argocd-deploy-ssh', usernameVariable: 'ARGO_SSH_USER', "
            "keyFileVariable: 'ARGO_SSH_KEY')",
            "file(credentialsId: 'argocd-deploy-known-hosts', variable: 'ARGO_SSH_HOST_KEYS')",
        )
        for job in ('argocd/Jenkinsfile', 'argocd/config-review/Jenkinsfile'):
            with self.subTest(job=job):
                script = ' '.join((HERE.parent / job).read_text(encoding='utf8').split())
                self.assertEqual(script.count("credentialsId: 'argocd-"), len(bindings))
                for binding in bindings:
                    self.assertEqual(script.count(binding), 1)

    def test_single_poller_and_no_deployment_access(self):
        for job in ('frontend', 'backend', 'ml', 'dispatcher'):
            text = (HERE.parent / job / 'Jenkinsfile').read_text(encoding='utf8')
            self.assertEqual(text.count('pollSCM('), int(job == 'dispatcher'))
            self.assertNotIn('deploy-image.sh', text)
            self.assertNotIn('argocd-', text)
            self.assertEqual('dockerhub-push' in text, job == 'dispatcher')
        self.assertEqual(text.count('checkout scm'), 1)
        self.assertIn('GIT_PREVIOUS_SUCCESSFUL_COMMIT', text)
        self.assertIn("mode == 'normal'", text)
        self.assertIn("revision.GIT_BRANCH == 'origin/dev'", text)
        self.assertIn('publish = trusted &&', text)
        self.assertLess(text.index('if (!trusted)'), text.index('dockerhub-pull'))
        self.assertLess(text.index('build-image.sh'), text.index('dockerhub-push'))
        self.assertLess(text.index('publish.sh'), text.index('ci.py collect'))
        self.assertFalse(yaml.safe_load((HERE / 'plan-agent.yaml').read_text())['spec']['automountServiceAccountToken'])


# The shell runs inside an isolated PATH. No real registry or Docker daemon is needed.
FAKE = """#!/bin/sh
set -eu
echo "$1" >> trace
case "$1" in
  image)
    case "$4" in
      *Labels*) echo "$SHA" ;;
      *RepoDigests*) echo "seonghyeonjo2/final-project@$DIGEST" ;;
      *) if [ "$MODE" = conflict ] && [ -f pulled ]; then echo different; else echo tested; fi ;;
    esac ;;
  login) read -r secret || [ "$secret" = dummy ] ;;
  pull)
    if [ "$MODE" = missing ] && [ ! -f pushed ]; then echo 'manifest unknown' >&2; exit 1; fi
    if [ "$MODE" = denied ]; then echo 'unauthorized' >&2; exit 1; fi
    touch pulled ;;
  push) touch pushed ;;
  *) exit 2 ;;
esac
"""


class PublishTests(unittest.TestCase):
    def attempt(self, mode, tag=None, *, tested="tested", check=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            fake = root / 'docker'
            fake.write_text(FAKE, encoding='utf8', newline='\n')
            fake.chmod(0o700)
            shutil.copyfile(HERE / 'publish.sh', root / 'publish.sh')
            shell = str(Path(os.environ['ProgramFiles']) / 'Git/bin/bash.exe') if os.name == 'nt' else 'sh'
            result = subprocess.run([shell, '-c', 'PATH="$PWD:/usr/bin:/bin"; export PATH; '
                                      'test "$(command -v docker)" = "$PWD/docker" || exit 99; '
                                      'sh publish.sh "$TAG" "$SHA" "$TESTED" ' + ('--check-only' if check else '')], cwd=root,
                                    env=dict(os.environ, MODE=mode, SHA=SHA, DIGEST=DIGEST, TESTED=tested,
                                             DOCKERHUB_USERNAME='fixture', DOCKERHUB_TOKEN='dummy',
                                             TAG=tag or f'{ci.REPO}:web-sha-{SHA[:7]}'),
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 99)
            self.assertNotIn('dummy', result.stdout + result.stderr)
            trace = root / 'trace'
            return result, trace.read_text().splitlines() if trace.exists() else []

    def test_batch_preflight_blocks_every_push_on_last_mismatch(self):
        commands = []
        for role, tested in [('web', 'tested'), ('api', 'tested'), ('data06', 'changed')]:
            result, calls = self.attempt('missing', f'{ci.REPO}:{role}-sha-{SHA[:7]}',
                                         tested=tested, check=True)
            commands.extend(calls)
            self.assertEqual(result.returncode == 0, tested == 'tested')
            self.assertFalse(result.stdout)
        self.assertEqual(commands, ['image'] * 5)

    def test_changed_tag_after_preflight_cannot_publish(self):
        for tested in ('', 'changed'):
            result, commands = self.attempt('missing', tested=tested)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(commands, ['image'])

    def test_batch_gate_precedes_credentials(self):
        job = (HERE / 'Jenkinsfile').read_text(encoding='utf8')
        checks = job.index('for (leader in leaders)')
        gate = job.index('if (verified.size()')
        preflight = job.index('--check-only')
        login = job.index('dockerhub-push')
        self.assertLess(checks, job.index('verified[target] = sh'))
        self.assertLess(job.index('modelPairChecked = true'), gate)
        self.assertLess(gate, job.index('if (publish && builds)'))
        self.assertLess(gate, preflight)
        self.assertLess(preflight, login)
        self.assertEqual(job[gate:login].count('for (target in builds)'), 2)
        self.assertEqual(job.count('dockerhub-push'), 1)
        self.assertLess(login, job.index('ci.py collect'))
        self.assertIn('!verified.keySet().containsAll(builds)', job)
        self.assertIn("dir(\"check-", job)
        self.assertNotIn('podTemplate(', job[checks:login])
        self.assertNotIn('node(POD_LABEL)', job[checks:login])
        pod = yaml.safe_load((HERE / 'batch-agent.yaml').read_bytes())['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual([v['name'] for v in pod['volumes']], ['docker-data'])
        self.assertIn('emptyDir', pod['volumes'][0])
        self.assertIn("pods[kind]", job)
        self.assertEqual(job.count("'dispatcher/batch-agent'"), 2)

    def test_dedicated_worker_tag(self):
        result, commands = self.attempt('missing', f'{ci.REPO}:conversion-worker-sha-{SHA[:7]}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), DIGEST)
        self.assertEqual(commands.count('push'), 1)

    def test_first_publish_and_read_back(self):
        result, commands = self.attempt('missing')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), DIGEST)
        self.assertEqual(commands.count('push'), 1)
        self.assertEqual(commands.count('pull'), 2)

    def test_existing_verified_image_is_reused(self):
        result, commands = self.attempt('exists', f'{ci.REPO}:ml-train-sha-{SHA}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('push', commands)
        self.assertEqual(result.stdout.strip(), DIGEST)

    def test_wrong_image_or_auth_failure_never_pushes(self):
        for mode in ('conflict', 'denied'):
            result, commands = self.attempt(mode)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('pull', commands)
            self.assertNotIn('push', commands)

    def test_publish_daily_controller_receipt(self):
        result, commands = self.attempt('missing', f'{ci.REPO}:airflow-task-sha-{SHA[:7]}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), DIGEST)
        self.assertEqual(commands.count('push'), 1)

    def test_wrong_tag_blocked_before_login(self):
        for tag in ('other/app:web-sha-1234567', f'{ci.REPO}:web-sha-7654321', f'{ci.REPO}:latest'):
            result, commands = self.attempt('missing', tag)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(commands)
