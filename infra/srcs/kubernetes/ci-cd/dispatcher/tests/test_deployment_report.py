"""Offline CD evidence, partial recovery and SSH review-only packaging."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_release import ARGO, SHA
import deployment_report as report
import notify_cd
import notify_ci
import probe_policy


def event(app, action, second=0, **kw):
    return dict(app=app, event=action, time=f'2026-12-31T15:00:{second:02}+00:00', **kw)


class Evidence(unittest.TestCase):
    def setUp(self):
        self.plan = dict(commit=SHA, applications={'frontend': {}, 'backend': {}, 'mlflow': {}})
        self.events = [
            event('frontend', 'started'), event('backend', 'started'),
            event('mlflow', 'service-held', decision='WAIT'),
            event('backend', 'verification-failed', 1),
            event('backend', 'recovery-checked', 2, gitops=SHA),
            event('backend', 'restored', 6, revision=SHA),
            event('frontend', 'service-checked', 7, gitops=SHA),
            event('frontend', 'verified', 9, gitops=SHA, state={'sensitive': 'private'}),
            event('batch', 'service-recovery', 10), event('batch', 'release-complete', 11)]

    def test_partial_result_preserves_individual_check_times(self):
        summary = report.summarize(self.plan, self.events, '22', True)
        apps = summary['services']
        self.assertEqual(apps['frontend']['status'], 'deployed')
        self.assertEqual(apps['backend']['status'], 'restored')
        self.assertEqual(apps['mlflow']['status'], 'held')
        self.assertEqual(apps['frontend']['times_kst']['verified'], '2027-01-01T00:00:07+09:00')
        self.assertEqual(apps['backend']['times_kst']['restored'], '2027-01-01T00:00:02+09:00')
        self.assertNotIn('private', json.dumps(summary))

    def test_early_verified_is_not_success_after_rollback(self):
        rows = [event('backend', 'started'), event('backend', 'verified'), event('backend', 'restored')]
        summary = report.summarize(self.plan, rows, '22', False)
        self.assertEqual(summary['services']['backend']['status'], 'restored')

    def test_missing_success_ledger_or_final_event_never_means_deployed(self):
        for events, recorded in [(self.events, False), (self.events[:-1], True)]:
            result = report.summarize(self.plan, events, '22', recorded)
            self.assertEqual(result['services']['frontend']['status'], 'review')

    def test_lock_retained_overrides_restoration(self):
        rows = self.events + [event('batch', 'lock-retained')]
        report_rows = report.summarize(self.plan, rows, '22', False)['services']
        self.assertEqual(report_rows['backend']['status'], 'review')

    def test_missing_time_is_not_invented(self):
        self.assertIsNone(report.kst('2026-12-31T12:34:56'))
        self.assertIsNone(report.kst('not-a-time'))

    def test_wrong_build_or_sha_cannot_add_card_fields(self):
        summary = report.summarize(self.plan, self.events, '22', True)
        self.assertFalse(notify_cd.service_times(summary, self.plan, '23'))
        self.assertFalse(notify_cd.service_times(summary, dict(self.plan, commit='b'*40), '22'))

    def test_jenkins_artifact_and_existing_card(self):
        out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(report, 'OUT', out))
        self.enterContext(patch.object(notify_cd, 'OUT', out))
        self.enterContext(patch.dict(os.environ, BUILD_NUMBER='22', CD_NOTICE_ROLLOUT_OK='true',
                                     CD_DISCORD_WEBHOOK='unused', CD_NOTICE_STEP='record',
                                     CD_NOTICE_RESULT='UNSTABLE'))
        (out/'plan.json').write_text(json.dumps(self.plan))
        (out/'deployment.jsonl').write_text('\n'.join(map(json.dumps, self.events)))
        (out/'cd-success.json').write_text('{}')
        report.main()
        self.assertEqual(json.loads((out/'service-results.json').read_bytes())['build'], '22')
        with patch.object(notify_ci, 'send') as send:
            notify_cd.main()
        send.assert_called_once()
        card = send.call_args.args[1]
        fields = {f['name']: f['value'] for f in card['embeds'][0]['fields']}
        times = fields['서비스별 확인 시각 (KST)']
        self.assertIn('backend · 복구 01-01 00:00:02', times)
        self.assertIn('frontend · 검증 01-01 00:00:07', times)
        self.assertEqual(card['allowed_mentions']['parse'], [])
        self.assertNotIn('private', json.dumps(card))
        script = (ARGO / 'Jenkinsfile').read_text(encoding='utf8')
        self.assertLess(script.index('deployment_report.py'), script.index('service-results.json'))

    def test_review_has_only_pinned_lf_files_and_no_dispatcher(self):
        out = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'review'
        manifest = probe_policy.prepare(None, out)
        self.assertEqual(set(manifest), set(probe_policy.PROBES))
        self.assertEqual(manifest, json.loads((out/'manifest.json').read_bytes()))
        self.assertFalse((out/'dispatch.py').exists())
        for name, digest in manifest.items():
            data = (out/(digest + '-' + name)).read_bytes()
            self.assertNotIn(b'\r', data)
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
        with self.assertRaises(FileExistsError):
            probe_policy.prepare(None, out)

    def test_unreviewed_dispatcher_still_blocked(self):
        out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = out/'dispatch.py'
        source.write_text('unknown')
        with self.assertRaises(ValueError):
            probe_policy.prepare(source, out/'candidate')
        self.assertFalse((out/'candidate').exists())
