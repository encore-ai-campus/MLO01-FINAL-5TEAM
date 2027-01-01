"""Exercise model pairing, digest handling and fail-closed paths without a registry."""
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
import detect_changes as detector

COMMIT = '12ab' * 10
SUFFIX = '@sha256:' + 'c' * 64
API = f'{ci.REPO}:api-sha-{COMMIT[:7]}{SUFFIX}'
ML = f'{ci.REPO}:ml-train-sha-{COMMIT}{SUFFIX}'


class ComparisonPlan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, path, doc):
        file = self.root / 'infra/srcs/kubernetes' / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(yaml.safe_dump(doc), encoding='utf8')

    def api(self, ref):
        containers = [{'name': 'sidecar', 'image': 'unused'}, {'name': 'fastapi', 'image': ref}]
        self.write('backend/deployment.yaml', {'spec': {'template': {'spec': {'containers': containers}}}})

    def ml(self, ref):
        self.write('airflow/worker-release.yaml', {'data': {'gitCommit': COMMIT, 'image': ref}})

    def test_reuse_matrix(self):
        self.api(API.replace(SUFFIX, '@sha256:' + 'd'*64))
        self.ml(ML.replace(SUFFIX, '@sha256:' + 'e'*64))
        refs = {'backend': API, 'ml': ML, 'frontend': 'web' + SUFFIX}
        # Exercise the actual files Jenkins reads. Each side is unchanged, reused or new.
        for api in ('unchanged', 'reused', 'new'):
            for ml in ('unchanged', 'reused', 'new'):
                for web in ('unchanged', 'new'):
                    states = dict(backend=api, ml=ml, frontend=web)
                    with self.subTest(**states), tempfile.TemporaryDirectory() as tmp:
                        out = Path(tmp) / 'results'
                        builds = sorted(k for k, v in states.items() if v == 'new')
                        tags = {k: refs[k].split('@')[0] for k, v in states.items() if v != 'unchanged'}
                        reused = {k: refs[k] for k, v in states.items() if v == 'reused'}
                        plan = dict(tags=tags, reused=reused, ci=dict(checks=[]), base=None,
                                    head=COMMIT, review_required=False, unmapped=[])
                        with patch.object(ci, 'OUT', out), patch.object(ci, 'prepare', return_value=plan), \
                                patch.object(ci, 'gitops_plan', return_value=self.root / 'infra/srcs/kubernetes'), \
                                patch.object(sys, 'argv', ['ci.py', 'plan', '--head', COMMIT, '--gitops-root', tmp]):
                            ci.main()
                        self.assertEqual((out / 'builds').read_text().split(), builds)
                        leaders = (out / 'leaders').read_text().split()
                        self.assertEqual(leaders.count('frontend'), int(web == 'new'))
                        models = [job for job in leaders if job in ('backend', 'ml')]
                        if api == ml == 'unchanged':
                            self.assertEqual(models, [])
                            self.assertEqual(plan['model_pair'], {})
                            continue
                        self.assertEqual(models, ['ml' if ml == 'new' and api != 'new' else 'backend'])
                        for job, pin in [('backend', 'd'), ('ml', 'e')]:
                            expected = refs[job].replace(SUFFIX, '@sha256:' + pin*64)
                            if states[job] != 'unchanged':
                                expected = reused.get(job, tags[job])
                            self.assertEqual((out / ('compat-' + job)).read_text(), expected)

    def test_incomplete_pair_cannot_run(self):
        for builds, pair in [(['backend'], {}), ([], {'ml': ML}), ([], {'backend': API, 'ml': ''})]:
            with self.assertRaises(ValueError):
                ci.image_leaders(builds, pair)

    def test_only_training_changes_do_not_rebuild_the_api(self):
        builds = detector.plan(['ml/rec_model/ranking_training.py'], detector.load_rules())['ci']['builds']
        self.assertEqual(set(builds), {'ml'})
        self.api(API)
        self.assertEqual(ci.model_pair({'ml': 'new'}, self.root), {'backend': API, 'ml': 'new'})

    def test_api_change_tests_against_git_training_release(self):
        self.ml(ML)
        tags = {'backend': 'new', 'frontend': 'web'}
        self.assertEqual(ci.model_pair(tags, self.root), {'backend': 'new', 'ml': ML})
        self.assertNotIn('ml', tags)

    def test_both_new_or_unrelated_builds_need_no_baseline(self):
        tags = {'backend': 'new-api', 'ml': 'new-ml'}
        self.assertEqual(ci.model_pair(tags, self.root), tags)
        self.assertEqual(ci.model_pair({'frontend': 'web'}, self.root), {})

    def test_invalid_or_missing_pin_cannot_silently_skip_verification(self):
        with self.assertRaises(FileNotFoundError):
            ci.model_pair({'backend': 'new'}, self.root)
        for ref in (ML.replace(COMMIT, 'b' * 40), ML.split('@')[0], ML[:-1], API):
            self.ml(ref)
            with self.assertRaises(ValueError):
                ci.model_pair({'backend': 'new'}, self.root)
        for ref in (API.replace(ci.REPO, 'other'), API.split('@')[0], API + '0', ML):
            self.api(ref)
            with self.assertRaises(ValueError):
                ci.model_pair({'ml': 'new'}, self.root)


# The fake CLI records invocations and never connects to a daemon.
FAKE = """#!/bin/sh
echo "$*" >> commands
case "$1" in
    login) cat >/dev/null ;;
    pull) exit 0 ;;
    image) echo "$5" ;;
    run)
        cat >/dev/null
        case "$*" in
            *' -B -') [ "$MODE" = empty ] || echo '{}' ;;
            *' -B -c '*) [ "$MODE" != reject ] ;;
            *) exit 2 ;;
        esac ;;
    *) exit 2 ;;
esac
"""


class IsolatedCommands(unittest.TestCase):
    def invoke(self, script, *args, mode='ok'):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = root / 'docker'
            fake.write_text(FAKE, encoding='utf8', newline='\n')
            fake.chmod(0o700)
            shutil.copyfile(script, root / 'check.sh')
            for name in ('make_model_case.py', 'verify_model_case.py'):
                (root / name).write_text('pass', encoding='ascii')
            shell = str(Path(os.environ['ProgramFiles']) / 'Git/bin/bash.exe') if os.name == 'nt' else 'sh'
            result = subprocess.run([shell, '-c', 'PATH="$PWD:/usr/bin:/bin"; export PATH; '
                                     'test "$(command -v docker)" = "$PWD/docker" || exit 99; '
                                     'sh check.sh "$@"', 'check', *args], cwd=root, capture_output=True, text=True,
                                    env=dict(os.environ, MODE=mode, PULL_USER='fixture', PULL_TOKEN='dummy'))
            self.assertNotEqual(result.returncode, 99)
            trace = root / 'commands'
            calls = trace.read_text().splitlines() if trace.exists() else []
            self.assertNotIn('dummy', str(calls) + result.stderr + result.stdout)
            return result.returncode, calls

    def test_pull_only_pinned_counterpart(self):
        for ref in (ML, API):
            code, calls = self.invoke(HERE / 'pull-model-base.sh', ref)
            self.assertEqual(code, 0)
            self.assertEqual(calls, ['login --username fixture --password-stdin', 'pull ' + ci.REPO + SUFFIX])
        for ref in (ML[:-1], API.replace('api-', 'web-'), API.replace(COMMIT[:7], 'bad'), ML.split('@')[0]):
            code, calls = self.invoke(HERE / 'pull-model-base.sh', ref)
            self.assertNotEqual(code, 0)
            self.assertEqual(calls, [])

    def test_offline_pair_and_error_propagation(self):
        for mode, count in [('ok', 2), ('empty', 1), ('reject', 2)]:
            code, calls = self.invoke(HERE.parent / 'backend/check-model-compatibility.sh', API, 'new-ml', mode=mode)
            self.assertEqual(code == 0, mode == 'ok')
            self.assertTrue(calls[0].endswith(ci.REPO + SUFFIX))
            runs = [line for line in calls if line.startswith('run ')]
            self.assertEqual(len(runs), count)
            self.assertIn('new-ml -B -', runs[0])
            for line in runs:
                self.assertIn('--network none', line)
                self.assertIn('--pull never', line)

    def test_jenkins_checks_pair_before_requesting_publication_credentials(self):
        text = (HERE / 'Jenkinsfile').read_text(encoding='utf8')
        self.assertLess(text.index('build-image.sh'), text.index('check-model-compatibility.sh'))
        self.assertLess(text.index('check-model-compatibility.sh'), text.index('dockerhub-push'))
        self.assertLess(text.index('Private baseline'), text.index('pull-model-base.sh'))
        self.assertIn("leaders = readFile('.ci-results/leaders').tokenize()", text)
        self.assertIn("for (other in models - selected.findAll { it in builds })", text)
        self.assertLess(text.index('check-model-compatibility.sh'), text.index('modelPairChecked = true'))
        self.assertLess(text.index('if (modelImages && !modelPairChecked &&'), text.index('ci.py collect'))
