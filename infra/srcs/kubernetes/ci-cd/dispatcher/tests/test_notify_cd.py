import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from test_release import ARGO, SHA
import notify_ci
import notify_cd


class CDNotice(unittest.TestCase):
    def setUp(self):
        self.env = dict(BUILD_NUMBER="42", CD_NOTICE_RESULT="SUCCESS",
                        CD_NOTICE_STEP="record", CD_NOTICE_ROLLOUT_OK="true")
        self.plan = dict(commit=SHA, applications={"frontend": {}, "backend": {}},
                         suspended_operator={"spark-decision-operator": {}})

    def card(self, events, *, approval=None, incomplete=False):
        return notify_cd.payload(self.env, self.plan, approval or {}, events, incomplete)

    def fields(self, events, **kwargs):
        card = self.card(events, **kwargs)["embeds"][0]
        return {field["name"]: field["value"] for field in card["fields"]}

    def test_success_and_staged_operator(self):
        events = [dict(app="frontend", event="verified"),
                  dict(app="spark-decision-operator", event="verified-suspended")]
        card = self.card(events)
        fields = self.fields(events)
        self.assertIn("배포 성공", card["embeds"][0]["title"])
        self.assertEqual(fields["서비스 검증 통과"], "frontend")
        self.assertEqual(fields["Spark 중지 상태에서 변경 확인"], "spark-decision-operator")
        self.assertEqual(card["allowed_mentions"]["parse"], [])

    def test_failure_and_partial_recovery(self):
        self.env.update(CD_NOTICE_RESULT="FAILURE", CD_NOTICE_ROLLOUT_OK="false", CD_NOTICE_STEP="rollout")
        events = [dict(app="frontend", event="started"), dict(app="frontend", event="verified"),
                  dict(app="backend", event="started"), dict(app="batch", event="failed", reason="CalledProcessError"),
                  dict(app="frontend", event="restored"),
                  dict(app="backend", event="manual-recovery", reason="no approved backwards compatibility"),
                  dict(app="batch", event="lock-retained")]
        fields = self.fields(events)
        self.assertEqual(fields["이전 버전 복구 확인"], "frontend")
        self.assertEqual(fields["수동 확인 대상"], "backend")
        self.assertNotIn("서비스 검증 통과", fields)
        self.assertIn("호환성 확인", fields["실패·복구 사유"])
        self.assertIn("유지", fields["배포 잠금"])
        fields = self.fields(events[:5] + [dict(app="backend", event="restored")])
        self.assertEqual(fields["이전 버전 복구 확인"], "backend, frontend")
        self.assertNotIn("수동 확인 대상", fields)

    def test_rejection_expiry_no_change_incomplete_and_post_failure(self):
        self.assertIn("배포 대상 없음", self.card([dict(event="nothing-to-deploy")])["embeds"][0]["title"])
        self.assertIn("배포 확인 필요", self.card([], incomplete=True)["embeds"][0]["title"])
        self.assertIn("배포 확인 필요", self.card([dict(app="frontend", event="verified"),
                                                dict(app="batch", event="error")])["embeds"][0]["title"])
        self.env.update(CD_NOTICE_RESULT="FAILURE", CD_NOTICE_ROLLOUT_OK="false", CD_NOTICE_STEP="approval")
        for decision, label in (("reject", "배포 거절"), ("expired", "배포 승인 만료")):
            self.assertIn(label, self.card([], approval={"decision": decision})["embeds"][0]["title"])
        self.env.update(CD_NOTICE_ROLLOUT_OK="true", CD_NOTICE_STEP="record")
        fields = self.fields([dict(app="frontend", event="started"), dict(app="frontend", event="verified")])
        self.assertNotIn("수동 확인 대상", fields)
        self.assertIn("기록 저장", fields["마지막 단계"])

    def test_interrupted_journal_and_redaction(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "deployment.jsonl"
            path.write_bytes(b'{"app":"frontend","event":"started"}\n{"event":"broken')
            rows, incomplete = notify_cd.audit_rows(path)
        self.assertTrue(incomplete)
        self.env.update(CD_NOTICE_RESULT="ABORTED", CD_NOTICE_ROLLOUT_OK="false")
        rows.append(dict(app="batch", event="error", reason="https://secret.invalid @everyone"))
        card = self.card(rows, incomplete=incomplete)
        encoded = json.dumps(card, ensure_ascii=False)
        self.assertIn("수동 확인 대상", encoded)
        self.assertIn("frontend", encoded)
        self.assertNotIn("secret.invalid", encoded)
        self.assertNotIn("@everyone", encoded)

    def test_main_and_jenkins_credential_boundaries(self):
        script = (ARGO / "Jenkinsfile").read_text(encoding="utf8")
        self.assertLess(script.index("sshUserPrivateKey("), script.index("team5-cd-discord-webhook"))
        self.assertIn("notifyRun && env.CD_DISCORD_ENABLED == 'true'", script)
        self.assertEqual(script.count("notify_cd.py"), 1)
        self.assertIn("기존 배포 결과를 유지", script)
        self.env["CD_DISCORD_WEBHOOK"] = "https://discord.com/api/webhooks/123/example"
        with patch.dict("os.environ", self.env), patch.object(notify_ci, "send") as send:
            send.side_effect = RuntimeError("private webhook details")
            with self.assertRaises(SystemExit) as error:
                runpy.run_path(str(ARGO / "notify_cd.py"), run_name="__main__")
        self.assertNotIn("private webhook details", str(error.exception))
        send.assert_called_once()
