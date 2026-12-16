"""Run actual Bash launchers, replacing only the final replay process with an argv recorder."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == 'posix' and shutil.which('bash'), 'POSIX Bash required (WSL is supported)')
class ReplayLaunchScriptTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='team5-replay-launch-')
        self.addCleanup(self.directory.cleanup)
        folder = Path(self.directory.name)
        shim = folder / 'python3'
        # Validation is executed by real Python against the real replay policy;
        # only the final -m reco.replay_parquet command is replaced.
        shim.write_text('''#!/usr/bin/env bash
set -euo pipefail
if [[ "${1-}" == "-u" && "${2-}" == "-m" && "${3-}" == "reco.replay_parquet" ]]; then
  exec "$REPLAY_TEST_PYTHON" "$REPLAY_TEST_RECORDER" "$@"
fi
exec "$REPLAY_TEST_PYTHON" "$@"
''', encoding='utf-8')
        shim.chmod(0o700)
        recorder = folder / 'recorder.py'
        recorder.write_text('''import json,os,sys
print(json.dumps({'argv':sys.argv[1:],'no_day_pause':os.getenv('DATA06_REPLAY_NO_DAY_PAUSE'),
                  'remote_control':os.getenv('DATA06_REPLAY_REMOTE_CONTROL')}))
''', encoding='utf-8')
        self.env = {**os.environ, 'PATH': str(folder) + os.pathsep + os.environ['PATH'],
                    'PYTHONPATH': str(ROOT), 'REPLAY_TEST_PYTHON': sys.executable,
                    'REPLAY_TEST_RECORDER': str(recorder), 'RUN_ID': 'launch-local',
                    'ACTION_TOPIC': 'launch-local-actions', 'KAFKA_BOOTSTRAP_SERVERS': 'not-connected:9092',
                    'REPLAY_PARQUET_PATH': '/not-opened/workload.parquet'}
        for key in ('DATA06_REPLAY_SPEED', 'DATA06_DECISION_ID_RETENTION_SECONDS',
                    'DATA06_REPLAY_REMOTE_CONTROL', 'DATA06_REPLAY_NO_DAY_PAUSE'):
            self.env.pop(key, None)

    def run_script(self, script, updates=None):
        env = {**self.env, **(updates or {})}
        return subprocess.run(['bash', str(ROOT / 'scripts' / script)], env=env,
                              capture_output=True, text=True, timeout=10)

    def test_ten_and_fifteen_reach_both_modes(self):
        evidence = []
        for script, mode, disabled in [('start_rehearsal.sh', '--remote-control', 'no_day_pause'),
                                       ('start_long_replay.sh', '--no-day-pause', 'remote_control')]:
            for speed in ('10', '15'):
                with self.subTest(script=script, speed=speed):
                    r = self.run_script(script, {'DATA06_REPLAY_SPEED': speed,
                                                'DATA06_REPLAY_REMOTE_CONTROL': '1',
                                                'DATA06_REPLAY_NO_DAY_PAUSE': '1'})
                    self.assertEqual(r.returncode, 0, r.stderr)
                    result = json.loads(r.stdout); args = result['argv']
                    self.assertEqual(args[args.index('--speed') + 1], speed)
                    self.assertEqual(args[args.index('--decision-id-retention-seconds') + 1], '10800')
                    self.assertEqual(args[args.index('--replay-run-id') + 1], 'launch-local')
                    self.assertIn(mode, args)
                    self.assertEqual(result[disabled], '0')
                    self.assertEqual(args[3], '/not-opened/workload.parquet')
                    evidence.append({'script': script, 'configured_speed': speed, **result})
        if target := os.getenv('REPLAY_LAUNCH_EVIDENCE'):
            Path(target).write_text(json.dumps(evidence, indent=2), encoding='utf-8')

    def test_unset_defaults_to_ten_for_both_modes(self):
        for script in ('start_rehearsal.sh', 'start_long_replay.sh'):
            r = self.run_script(script)
            self.assertEqual(r.returncode, 0, r.stderr)
            args = json.loads(r.stdout)['argv']
            self.assertEqual(args[args.index('--speed') + 1], '10')

    def test_invalid_speed_never_starts_replay(self):
        for speed in ('', '0', '-1', 'nan', 'inf', 'wrong', '18'):
            with self.subTest(speed=speed):
                r = self.run_script('start_long_replay.sh', {'DATA06_REPLAY_SPEED': speed})
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(r.stdout, '')

    def test_configured_retention_is_used_and_checked(self):
        r = self.run_script('start_long_replay.sh', {'DATA06_REPLAY_SPEED': '15',
                                                  'DATA06_DECISION_ID_RETENTION_SECONDS': '12000'})
        self.assertEqual(r.returncode, 0, r.stderr)
        args = json.loads(r.stdout)['argv']
        self.assertEqual(args[args.index('--decision-id-retention-seconds') + 1], '12000')
        r = self.run_script('start_long_replay.sh', {'DATA06_REPLAY_SPEED': '15',
                                                  'DATA06_DECISION_ID_RETENTION_SECONDS': '9000'})
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, '')

    def test_shell_syntax(self):
        for script in ROOT.joinpath('scripts').glob('start*replay.sh'):
            r = subprocess.run(['bash', '-n', str(script)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run(['bash', '-n', str(ROOT / 'scripts/start_rehearsal.sh')], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_operator_control_and_bounded_window_are_forwarded(self):
        r = self.run_script('start_long_replay.sh', {
            'DATA06_REPLAY_OPERATOR_CONTROL': '1',
            'DATA06_REPLAY_START_UTC': '2019-11-01T00:00:00Z',
            'DATA06_REPLAY_END_UTC': '2019-11-01T06:00:00Z'})
        self.assertEqual(r.returncode, 0, r.stderr)
        args = json.loads(r.stdout)['argv']
        self.assertIn('--operator-control', args)
        self.assertEqual(args[args.index('--start') + 1], '2019-11-01T00:00:00Z')
        self.assertEqual(args[args.index('--end') + 1], '2019-11-01T06:00:00Z')


if __name__ == '__main__':
    unittest.main(verbosity=2)
