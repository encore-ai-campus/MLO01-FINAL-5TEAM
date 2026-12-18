"""Exercise the persisted retry cycle with temporary storage and fake dev revisions."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from test_release import ARGO, SHA, receipt, release
import pending_cd as pending


class PendingCD(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.path / 'pvc'
        self.root.mkdir()
        self.out = self.workspace('initial')
        self.candidate = dict(receipt('frontend'), base='b'*40, checks=['web'])
        self.plan = release.build_plan(self.candidate, feedback=False)
        self.write(self.out, self.candidate)
        self.now = int(time.time())
        self.env = {'BUILD_NUMBER': '8', 'CD_RECHECK_ENABLED': 'true', 'CD_APPLY_ENABLED': 'true'}
        self.enterContext(patch.dict(pending.os.environ, self.env, clear=True))
        self.local = self.enterContext(patch.object(pending, 'revision', return_value=SHA))
        self.remote = self.enterContext(patch.object(pending, 'dev', return_value=SHA))

    def workspace(self, name):
        out = self.path / name
        out.mkdir()
        return out

    def write(self, out, candidate):
        (out / 'candidate.json').write_bytes((json.dumps(candidate, indent=2) + '\n').encode())
        (out / 'plan.json').write_bytes((json.dumps(self.plan, indent=2) + '\n').encode())

    def audit(self, out, *events):
        rows = [dict(event='candidate', revision=SHA)]
        rows.extend(dict(event=event, reason='protected job active') for event in events)
        (out / 'deployment.jsonl').write_text('\n'.join(map(json.dumps, rows)), encoding='utf8')

    def waiting(self):
        pending.prepare(self.root, self.out, self.now, 19)
        self.audit(self.out, 'deferred')
        pending.save(self.root, self.out, self.now)
        return self.root / pending.PENDING

    def load_new(self, name='next', age=300):
        out = self.workspace(name)
        self.assertTrue(pending.take(self.root, out, self.now + age))
        (out / 'plan.json').write_bytes((self.out / 'plan.json').read_bytes())
        return out

    def test_wait_survives_agent_restart_and_is_consumed_on_retry(self):
        path = self.waiting()
        out = self.load_new()
        self.assertFalse(path.exists())
        self.assertEqual((out / 'candidate.json').read_bytes(), (self.out / 'candidate.json').read_bytes())
        self.assertFalse(pending.take(self.root, self.workspace('duplicate'), self.now + 300))
        self.audit(out, 'locked', 'deferred')
        pending.save(self.root, out, self.now + 300)
        record = json.loads(path.read_bytes())
        self.assertEqual((record['attempts'], record['created'], record['source_build']), (2, self.now, 19))
        final = self.load_new('final', age=600)
        pending.prepare(self.root, final, self.now + 600, None)
        self.assertFalse(path.exists())
        self.assertFalse((self.root / 'success.json').exists())

    def test_wait_after_change_or_without_final_deferred_cannot_be_saved(self):
        pending.prepare(self.root, self.out, self.now, 19)
        for events in [('started', 'deferred'), ('staging-suspended', 'deferred'),
                       ('lock-retained', 'deferred'), ('failed', 'deferred'), ('deferred', 'error'), ('verified',), ()]:
            self.audit(self.out, *events)
            with self.assertRaisesRegex(ValueError, 'waiting before changes'):
                pending.save(self.root, self.out, self.now)
        self.assertFalse((self.root / pending.PENDING).exists())

    def test_expiry_new_dev_or_changed_settings_discards_pending(self):
        for index, change in enumerate(('expired', 'dev', 'settings')):
            path = self.waiting()
            now = self.now
            with patch.dict(pending.os.environ):
                if change == 'expired':
                    now += pending.TTL
                elif change == 'dev':
                    self.remote.return_value = 'c'*40
                else:
                    pending.os.environ['CD_STREAM_RUN_ID'] = 'new-run'
                self.assertFalse(pending.take(self.root, self.workspace(str(index)), now))
            self.remote.return_value = SHA
            self.assertFalse(path.exists())

    def test_failed_git_fetch_preserves_pending_but_changed_plan_does_not_resume(self):
        path = self.waiting()
        self.remote.side_effect = OSError('temporarily unreachable')
        with self.assertRaises(OSError):
            pending.take(self.root, self.workspace('network'), self.now + 300)
        self.assertTrue(path.exists())
        self.remote.side_effect = None
        out = self.load_new()
        (out / 'plan.json').write_text(json.dumps(dict(self.plan, manual_manifests=['jenkins'])), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'changed'):
            pending.prepare(self.root, out, self.now + 300, None)
        self.assertFalse(path.exists())

    def test_new_ci_build_replaces_pending_but_old_ci_cannot_claim_it(self):
        path = self.waiting()
        with self.assertRaisesRegex(ValueError, 'newer CI'):
            pending.prepare(self.root, self.out, self.now, 18)
        self.assertTrue(path.exists())
        pending.prepare(self.root, self.out, self.now + 1, 20)
        self.assertFalse(path.exists())
        record = pending.verify(self.out, self.now + 1)
        self.assertEqual((record['source_build'], record['created']), (20, self.now))

    def test_discord_approval_reused_only_for_exact_plan_within_window(self):
        pending.os.environ['CD_DISCORD_APPROVAL_ENABLED'] = 'true'
        pending.prepare(self.root, self.out, self.now, 19)
        self.audit(self.out, 'deferred')
        folder = self.out
        _, binding = pending.discord_approval.load_request(folder)
        timestamp = datetime.fromtimestamp(self.now - 2, timezone.utc).isoformat()
        original = dict(**binding, decision='approve', build='8', time=timestamp, user='1')
        pending.atomic_write(folder / 'discord-approval.json', original)
        pending.save(self.root, folder, self.now)
        out = self.load_new()
        pending.os.environ['BUILD_NUMBER'] = '9'
        self.assertTrue(pending.restore_approval(out, self.now + 300))
        active = json.loads((out / 'discord-approval.json').read_bytes())
        self.assertEqual((active['build'], active['approved_build'], active['time']), ('9', '8', timestamp))
        self.audit(out, 'deferred')
        pending.save(self.root, out, self.now + 300)
        retry = self.load_new('expired', pending.APPROVAL_TTL)
        self.assertFalse(pending.restore_approval(retry, self.now + pending.APPROVAL_TTL))
        self.assertFalse((retry / 'discord-approval.json').exists())

    def test_manual_redeploy_not_queued_and_rejected_approval_does_not_save(self):
        self.write(self.out, dict(self.candidate, redeploy={'target': 'frontend'}))
        with self.assertRaisesRegex(ValueError, 'Invalid automatic'):
            pending.prepare(self.root, self.out, self.now, 19)
        self.write(self.out, self.candidate)
        pending.os.environ['CD_DISCORD_APPROVAL_ENABLED'] = 'true'
        pending.prepare(self.root, self.out, self.now, 19)
        self.audit(self.out, 'deferred')
        _, binding = pending.discord_approval.load_request(self.out)
        pending.atomic_write(self.out / 'discord-approval.json', dict(**binding, decision='reject', build='8'))
        with self.assertRaisesRegex(ValueError, 'approval'):
            pending.save(self.root, self.out, self.now)
        self.assertFalse((self.root / pending.PENDING).exists())

    def test_jenkins_only_rechecks_persisted_candidates_with_timer(self):
        script = (ARGO / 'Jenkinsfile').read_text(encoding='utf8')
        self.assertIn("&& env.CD_RECHECK_ENABLED == 'true' ? 'H/5 * * * *' : ''", script)
        self.assertIn("beforeAgent true", script)
        self.assertLess(script.index('test -f /var/lib/team5-success/pending-cd.json'), script.index('checkout scm'))
        self.assertIn("TimerTrigger$TimerTriggerCause", script)
        self.assertIn("if (!autoRecheck || params.REDEPLOY_SERVICE || params.CANDIDATE_JSON)", script)
        self.assertLess(script.index("pending + ' take'"), script.index("pending_cd.py approval"))
        self.assertLess(script.index("pending_cd.py verify"), script.index("argocd-deploy"))
        self.assertLess(script.index("status == 75"), script.index("pending_cd.py save"))
        self.assertLess(script.index("pending_cd.py save"), script.index("success.py cd"))
