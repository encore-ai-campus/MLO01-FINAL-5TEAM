"""Offline regression checks for the automatic and manual test boundaries."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

DISPATCH = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(DISPATCH), str(DISPATCH.parent / 'argocd')]
import checks
import data_gate
import deployment_policy as policy
import policy_checks as cd

SHA = 'b' * 40


class Profiles(unittest.TestCase):
    def test_targeted_cases_and_manual_discovery(self):
        self.assertEqual(checks.regression_cases({'frontend'}), {})
        counts = {'argocd': 10, 'build': 11, 'configuration': 12, 'dispatcher': 18, 'unclassified': 18}
        for key, expected in counts.items():
            suites = checks.regression_cases({key})
            self.assertEqual(sum(map(len, suites.values())), expected)
            self.assertTrue(set(checks.COMMON_CASES) <= set(suites['dispatcher']))
        with patch.object(checks, 'python') as run:
            checks.regression({'frontend'}, False)
        self.assertEqual(run.call_count, 3)
        self.assertTrue(all('discover' in c.args for c in run.call_args_list))

    def test_unknown_keeps_review_and_runs_representative_tests(self):
        for field in ('unmapped', 'review_required'):
            plan = {field: ['unknown']}
            with patch.object(checks, 'run_suites') as run:
                checks.run_profile(Mock(core=True, data_checked=True), set(), plan)
            run.assert_called_once_with({'unclassified'}, gitops=False, core=True, data_checked=True)
            self.assertEqual(plan, {field: ['unknown']})


class CommitReceipt(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = root / 'checkpoint.json'
        self.out = root / 'reports'
        self.enterContext(patch.dict(os.environ, CI_REVISION=SHA, BUILD_NUMBER='12',
                                     CI_DATA_INITIAL_BASE=SHA, FULL_REBUILD='false'))
        self.enterContext(patch.multiple(data_gate, STATE=self.state, REPORTS=self.out))
        self.enterContext(patch.object(data_gate, 'revisions', return_value=[SHA]))
        self.runners = self.enterContext(patch.object(data_gate, 'require_runners'))
        self.install = self.enterContext(patch.object(checks, 'install_data_dependencies'))
        self.batch = self.enterContext(patch.object(data_gate.subprocess, 'run', side_effect=RuntimeError('fresh')))
        self.record = dict(head=SHA, base='a' * 40, passed=True, build=11)

    def write(self, **updates):
        self.state.write_text(json.dumps(dict(self.record, **updates)), encoding='utf8')

    def test_reuse_keeps_original_evidence_and_writer_lock(self):
        self.write()
        self.assertEqual(data_gate.check(), 0)
        self.runners.assert_called_once_with([SHA])
        self.batch.assert_not_called()
        self.install.assert_not_called()
        report = json.loads((self.out / 'result.json').read_bytes())
        self.assertEqual((report['mode'], report['commits']), ('reuse', []))
        receipt = json.loads((self.out / 'checked.json').read_bytes())
        self.assertEqual((receipt['tested_build'], receipt['reused_from']), (11, 11))
        data_gate.save(self.state, receipt)
        with self.assertRaises(ValueError):
            data_gate.save(self.state, receipt)
        os.environ['BUILD_NUMBER'] = '13'
        next_run = data_gate.reuse_receipt(self.state, SHA)
        self.assertEqual((next_run['tested_build'], next_run['reused_from']), (11, 12))

    def test_new_sha_initial_base_failure_and_full_rebuild_require_execution(self):
        for changes in (None, {'passed': False}, {'head': 'c' * 40}, {}):
            if changes is not None:
                self.write(**changes)
            if changes == {}:
                os.environ['FULL_REBUILD'] = 'true'
            with self.assertRaisesRegex(RuntimeError, 'fresh'):
                data_gate.check()
        self.assertEqual(self.batch.call_count, 4)

    def test_receipt_source_rechecked_on_save(self):
        self.write()
        receipt = data_gate.reuse_receipt(self.state, SHA)
        self.write(passed=False)
        with self.assertRaises(ValueError):
            data_gate.save(self.state, receipt)
        self.write(tested_build=99)
        with self.assertRaises(ValueError):
            data_gate.reuse_receipt(self.state, SHA)


class Observations(unittest.TestCase):
    def test_capacity_is_independent_but_inventory_is_shared_only_within_one_pass(self):
        api = Mock()
        api.remote.side_effect = ['{"items":[]}', 'requests'] * 2
        desired = dict(template=dict(spec=dict(terminationGracePeriodSeconds=60)), minReadySeconds=10)
        api.get.return_value = dict(spec=desired, status=dict(readyReplicas=2, availableReplicas=2))
        self.enterContext(patch.object(cd, 'deployment_and_maps', return_value=(desired, {})))
        self.enterContext(patch.object(cd, 'config_env_conflicts', return_value=[]))
        self.enterContext(patch.object(cd, 'rolling', return_value=True))
        capacity = self.enterContext(patch.object(cd, 'capacity', side_effect=[True, False] * 2))
        for count in (2, 4):
            facts = cd.observe(api, {'commit': SHA}, dict(frontend=policy.WEB, backend=policy.WEB))
            self.assertTrue(facts['frontend']['surge_capacity'])
            self.assertFalse(facts['backend']['surge_capacity'])
            self.assertEqual(api.remote.call_count, count)
            self.assertEqual(capacity.call_count, count)

    def test_lock_reads_fresh_jobs_after_acquisition_and_checks_each_scope(self):
        api = Mock()
        api.get.return_value = {'items': []}
        with patch.object(cd.job_guard, 'blocking', side_effect=[[], [], [], ['busy']]) as guard:
            cd.check_lock_activity(api, ('pipeline', 'redis'))
            with self.assertRaises(cd.Deferred):
                cd.check_lock_activity(api, ('pipeline', 'redis'))
        self.assertEqual(api.get.call_args_list, [call('jobs'), call('jobs')])
        self.assertEqual([c.args[1] for c in guard.call_args_list], ['pipeline', 'redis'] * 2)

    def test_unrelated_activity_does_not_enter_service_evidence(self):
        selected = {key: policy.RULES[key] for key in ('replay', 'conversion-request-worker')}
        with patch.object(cd, 'lock_activity', return_value={}), patch.object(cd, 'worker', return_value={}), \
                patch.object(cd, 'probe', return_value=dict(replay_idle=True, quality_ok=False)) as probe:
            result = cd.observe(Mock(), {}, selected)
        probe.assert_called_once()
        self.assertEqual(result['conversion-request-worker'], {})
        self.assertEqual(policy.decide(selected['replay'], result['replay'])['decision'], 'BLOCK')
