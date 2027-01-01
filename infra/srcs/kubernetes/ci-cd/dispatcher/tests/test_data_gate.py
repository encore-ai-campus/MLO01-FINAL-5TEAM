"""Offline checks for the data team's commit gate and the CI ledger boundary."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

DISPATCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISPATCH))
A, B, C = ('a' * 40, 'b' * 40, 'c' * 40)


class CommitGateTests(unittest.TestCase):
    def setUp(self):
        import data_gate

        self.gate = data_gate
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / 'archive'
        self.out.mkdir()
        self.state = self.root / 'data-tested.json'
        self.env = {'CI_BASE': A, 'CI_REVISION': C, 'BUILD_NUMBER': '51'}
        self.enterContext(patch.dict(os.environ, dict(self.env, CI_DATA_INITIAL_BASE='')))

    def report(self, revisions, failed=()):
        rows = []
        for sha in revisions:
            bad = sha in failed
            rows.append(dict(sha=sha, tests=2, passed=not bad, exit_code=int(bad)))
            end = 'FAILED (failures=1)' if bad else 'OK'
            (self.out / (sha + '.log')).write_text(f'Ran 2 tests in 0.01s\n\n{end}\n', encoding='utf8')
        return dict(base=A, head=C, commits=rows, passed=not failed)

    def test_mixed_failure_then_head_retry(self):
        batch = self.report([B, C], [B])
        self.assertFalse(self.gate.validate(batch, [B, C], self.out, 1))
        batch['commits'][0]['tests'] = 346
        (self.out / (B + '.log')).write_text(
            'Ran 346 tests in 5.1s\n\nFAILED (failures=4)\nIncomplete data pipeline tests: offline\n',
            encoding='utf8')
        self.assertFalse(self.gate.validate(batch, [B, C], self.out, 1))
        receipt = self.gate.receipt(self.state, A, False)
        self.assertFalse(self.state.exists())
        self.gate.save(self.state, receipt)
        self.assertEqual(self.gate.base_for(self.state), C)
        self.assertFalse((self.root / 'success.json').exists())
        os.environ['BUILD_NUMBER'] = '52'
        retry = self.report([C])
        retry['base'] = C
        self.assertTrue(self.gate.validate(retry, [C], self.out, 0))
        self.gate.save(self.state, self.gate.receipt(self.state, C, True))
        self.assertTrue(json.loads(self.state.read_bytes())['passed'])

    def test_complete_batch_and_bad_reports(self):
        batch = self.report([B, C])
        self.assertTrue(self.gate.validate(batch, [B, C], self.out, 0))
        for revisions in ([C], [C, B], [B], []):
            with self.assertRaises(ValueError):
                self.gate.validate(batch, revisions, self.out, 0)
        with self.assertRaises(ValueError):
            self.gate.validate(batch, [B, C], self.out, 1)
        batch['commits'][0]['tests'] = 0
        with self.assertRaises(ValueError):
            self.gate.validate(batch, [B, C], self.out, 0)

    def test_no_checkpoint_on_command_error_or_missing_log(self):
        batch = self.report([B, C], [C])
        log = self.out / (C + '.log')
        summary = 'Ran 2 tests in 0s\n\nFAILED (failures=1)'
        footer = '\nIncomplete data pipeline tests: offline'
        for output in ('fatal: invalid command', 'Ran 2 tests in 0s\n\nFAILED (skipped=1)' + footer,
                       summary + footer + '\nfatal: interrupted', summary + footer + footer,
                       summary + '\nIncomplete data pipeline tests: spark',
                       'unittest.loader._FailedTest\n' + summary + footer):
            log.write_text(output, encoding='utf8')
            with self.assertRaises(ValueError):
                self.gate.validate(batch, [B, C], self.out, 1)
        log.unlink()
        with self.assertRaises((ValueError, FileNotFoundError)):
            self.gate.validate(batch, [B, C], self.out, 1)
        self.assertFalse(self.state.exists())

    def test_missing_base_and_stale_writer(self):
        os.environ['CI_BASE'] = ''
        with self.assertRaises(ValueError):
            self.gate.base_for(self.state)
        os.environ['CI_DATA_INITIAL_BASE'] = A
        self.assertEqual(self.gate.base_for(self.state), A)
        receipt = self.gate.receipt(self.state, A, True)
        with self.assertRaises(ValueError):
            self.gate.save(self.state, dict(receipt, head=B))
        self.gate.save(self.state, receipt)
        with self.assertRaises(ValueError):
            self.gate.save(self.state, receipt)
        self.state.write_text('{}', encoding='utf8')
        with self.assertRaises(ValueError):
            self.gate.base_for(self.state)

    def test_missing_historical_runner_stops_before_tests(self):
        import checks

        with patch.object(self.gate, 'revisions', return_value=[B, C]), \
                patch.object(subprocess, 'check_output', return_value='missing\nblob\n'), \
                patch.object(checks, 'install_data_dependencies') as install:
            with self.assertRaisesRegex(ValueError, B):
                self.gate.check()
            install.assert_not_called()
            self.assertFalse(self.state.exists())

    def test_real_gate_on_private_history(self):
        import checks

        repo = self.root / 'fixture'
        repo.mkdir()
        script = repo / self.gate.GATE
        script.parent.mkdir(parents=True)
        script.write_bytes((DISPATCH.parents[4] / self.gate.GATE).read_bytes())
        with contextlib.chdir(repo), patch.object(checks, 'install_data_dependencies'), \
                patch.object(self.gate, 'STATE', self.state), patch.object(self.gate, 'REPORTS', Path('logs')):
            self.git('init', '-q')
            base = self.fixture('OK')
            broken = self.fixture('FAILED (failures=1)\nIncomplete data pipeline tests: offline')
            fixed = self.fixture('OK')
            os.environ.update(CI_BASE=base, CI_REVISION=fixed)
            self.assertEqual(self.gate.check(), 1)
            rows = json.loads(Path('logs/result.json').read_bytes())['commits']
            self.assertEqual([(r['sha'], r['passed']) for r in rows], [(broken, False), (fixed, True)])
            self.assertFalse(self.state.exists())
            os.environ['DATA_GATE_FAILED'] = 'true'
            with patch.object(self.gate, 'require_mount'), patch.object(sys, 'argv', ['data_gate.py', 'save']):
                self.assertEqual(self.gate.main(), 0)
            Path('logs').rename('old')
            os.environ['BUILD_NUMBER'] = '52'
            self.assertEqual(self.gate.check(), 0)
            retry = json.loads(Path('logs/result.json').read_bytes())['commits']
            self.assertEqual([row['sha'] for row in retry], [fixed])
            with self.assertRaises(ValueError):
                self.gate.revisions(base, broken)
            with patch.object(self.gate.subprocess, 'check_output', side_effect=[fixed, 'true']):
                with self.assertRaises(ValueError):
                    self.gate.revisions(base, fixed)

    def git(self, *args):
        return subprocess.check_output(['git', '-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
                                        '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=disabled',
                                        *args], text=True, stderr=subprocess.PIPE).strip()

    def fixture(self, outcome):
        runner = Path('infra/srcs/kubernetes/ci-cd/dispatcher/data_checks.py')
        runner.parent.mkdir(parents=True, exist_ok=True)
        runner.write_text("import os, sys\nassert sys.argv[1:] == ['offline']\n"
                          "assert 'CI_BASE' not in os.environ\nprint('Ran 2 tests in 0.01s')\n"
                          f"print({outcome!r})\nsys.exit({int(outcome != 'OK')})\n", encoding='utf8')
        self.git('add', '--', str(runner), self.gate.GATE)
        self.git('commit', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def test_jenkins_archives_before_writing_and_blocking(self):
        job = (DISPATCH / 'Jenkinsfile').read_text(encoding='utf8')
        order = ['data_gate.py check', 'archiveArtifacts(artifacts: ".ci-results/data-commits/',
                 "stash name: 'data-tested'", "unstash 'data-tested'", 'data_gate.py save',
                 'if (dataGateFailed)', 'success.py ci-preflight', '--verify-reuse', 'build-image.sh', '--check-only', 'dockerhub-push']
        positions = [job.index(part) for part in order]
        self.assertEqual(positions, sorted(positions))
