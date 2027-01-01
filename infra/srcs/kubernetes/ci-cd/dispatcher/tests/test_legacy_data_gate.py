"""Audit the #572 history exception without depending on the checkout's Git history."""
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

DISPATCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISPATCH))
OLD = 'c02c058320882177bfdac314e7184c328b1c146a'
PARENT = 'd66a16f8fb96d6c3e350e8ea5af30cc1508fe0a5'
HEAD = 'c' * 40


class HistoryTests(unittest.TestCase):
    def setUp(self):
        import data_gate

        self.outer = data_gate
        self.gate = runpy.run_path(str(DISPATCH.parents[4] / data_gate.GATE))

    def test_only_reviewed_infra_history_is_excluded(self):
        plan = self.gate['test_plan']
        commits = [OLD, 'b' * 40, HEAD]
        with patch('subprocess.check_output', side_effect=[PARENT, '', '', 'infra/docs/a.md\0']):
            self.assertEqual(plan(commits, HEAD), (commits[1:], [OLD]))
        self.assertEqual(plan([OLD], OLD), ([OLD], []))
        self.assertEqual(plan([HEAD], HEAD), ([HEAD], []))

    def test_merge_deleted_runner_and_data_changes_fail_closed(self):
        plan = self.gate['test_plan']
        for replies in ([PARENT + ' ' + HEAD], [PARENT, 'blob'], [PARENT, '', 'blob'],
                        [PARENT, '', '', 'infra/a\0data-pipeline/file.py\0'], [PARENT, '', '', '']):
            with self.subTest(replies=replies), patch('subprocess.check_output', side_effect=replies):
                self.assertEqual(plan([OLD, HEAD], HEAD), ([OLD, HEAD], []))

    def test_report_keeps_exclusion_out_of_test_count(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        args = ['gate', '--base', PARENT, '--head', HEAD, '--out', str(root / 'out')]
        tested = dict(sha=HEAD, tests=1, passed=True, exit_code=0)
        main = self.gate['main']
        with patch.object(sys, 'argv', args), patch.dict(main.__globals__, revisions=lambda *_: [OLD, HEAD],
                test_plan=lambda *_: ([HEAD], [OLD]), check=lambda *_: tested):
            self.assertEqual(main(), 0)
        result = json.loads((root / 'out/result.json').read_bytes())
        self.assertEqual(result['excluded_legacy_infra'], [OLD])
        self.assertEqual(result['commits'], [tested])

    def test_unreported_exclusion_cannot_advance_checkpoint(self):
        import checks

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out = root / 'out'
        self.enterContext(patch.multiple(self.outer, STATE=root / 'state', REPORTS=out))
        self.enterContext(patch.dict(os.environ, CI_BASE=PARENT, CI_DATA_INITIAL_BASE=PARENT, CI_REVISION=HEAD))
        self.enterContext(patch.object(self.outer, 'revisions', return_value=[OLD, HEAD]))
        self.enterContext(patch.object(checks, 'install_data_dependencies'))
        self.enterContext(patch('subprocess.check_output', side_effect=[PARENT, '', '', 'infra/a\0', 'blob\n']))

        def report(*args, **kwargs):
            out.mkdir()
            (out / 'result.json').write_text(json.dumps(dict(base=PARENT, head=HEAD)), encoding='utf8')

        with patch('subprocess.run', side_effect=report), self.assertRaisesRegex(ValueError, 'exclusions'):
            self.outer.check()
        self.assertFalse((out / 'checked.json').exists())
