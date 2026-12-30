"""Offline reapproval invariants for Jenkins storage administrators."""
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_release import SHA, receipt, release
import pending_cd as p
import reapprove as retry


class Reapproval(unittest.TestCase):
    def setUp(self):
        self.base = 'b' * 40
        self.args = SimpleNamespace(ci=76, cd=26, dev=SHA, main=self.base)
        self.enterContext(patch.dict(os.environ, {
            'CD_GITOPS_ENABLED': 'true', 'CD_GITOPS_IMAGE_APPS': 'frontend,delta',
            'CD_SPARK_PROFILE': 'spark-nov-full', 'CD_STREAM_ENABLED': 'true',
            'CD_RECOVERY_PAIRS': '{}'}, clear=True))
        candidate = dict(receipt('frontend', 'spark', feedback=True), gitops_revision=self.base)
        self.plan = release.preview(release.build_plan(candidate, feedback=True,
                                                      profile='spark-nov-full', streams=True))
        self.record = p.make_record(json.dumps(candidate), 76, int(time.time()))
        self.record.update(state='review', last_reason='recovery-blocked')
        block = dict(source=SHA, base=self.base, reason='missing recovery compatibility: delta')
        self.enterContext(patch.object(retry, 'check_history', return_value=(self.plan, block)))
        os.environ['CD_GITOPS_IMAGE_APPS'] = 'frontend'

    def test_timer_uses_original_bytes_and_requires_new_approval(self):
        fresh = retry.prepare(self.args, self.record)
        self.assertEqual(p.required(fresh), ({'web': {'frontend'}}, set()))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        p.atomic_write(root / p.PENDING, fresh)
        self.enterContext(patch.object(p, 'dev', return_value=SHA))
        self.enterContext(patch.object(p, 'revision', return_value=SHA))
        now = int(time.time())
        self.assertEqual(p.take(root, root, now), 0)
        self.assertEqual((root / 'candidate.json').read_bytes(), self.record['candidate_text'].encode())
        self.plan['applications']['delta']['action'] = 'hold-cutover'
        p.atomic_write(root / 'plan.json', self.plan)
        self.assertEqual(p.prepare(root, root, now), 0)
        self.assertFalse(p.restore_approval(root, now))
        self.assertFalse((root / p.REBUILD).exists())

    def test_reject_other_states(self):
        for changes in [dict(state='applying'), dict(approval={}), dict(source_build=75),
                        dict(last_reason='preflight-failed'), dict(rebuild_only=True)]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                retry.prepare(self.args, dict(self.record, **changes))

    def test_no_other_scope_change(self):
        os.environ['CD_GITOPS_IMAGE_APPS'] = 'frontend,feedback-bronze-1216'
        with self.assertRaises(ValueError):
            retry.prepare(self.args, self.record)
