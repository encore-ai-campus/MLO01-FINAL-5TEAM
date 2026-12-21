# 배포 결과 알림 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_notify_cd.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_notify_cd.py) |
| 시그니처 | `class CDNotice(unittest.TestCase)` · `def CDNotice.setUp(self)` · `def CDNotice.card(self, events, *, approval=..., incomplete=...)` · `def CDNotice.fields(self, events, **kwargs)` · `def CDNotice.test_success_and_staged_operator(self)` · `def CDNotice.test_failure_and_partial_recovery(self)` · `def CDNotice.test_rejection_expiry_no_change_incomplete_and_post_failure(self)` · `def CDNotice.test_interrupted_journal_and_redaction(self)` · `def CDNotice.test_main_and_jenkins_credential_boundaries(self)` |
| 파라미터 | `self` · `events` · `approval` · `incomplete` · `kwargs` |
| 호출 | `dict` · `notify_cd.payload` · `self.card` · `self.assertEqual` · `self.assertIn` · `self.fields` · `self.assertNotIn` · `self.env.update` · `Path` · `json.dumps` · `notify_cd.audit_rows` · `path.write_bytes` · `rows.append` · `self.assertTrue` · `tempfile.TemporaryDirectory` · `RuntimeError` · `patch.dict` · `patch.object` · `runpy.run_path` · `script.count` · `script.index` · `self.assertLess` · `self.assertRaises` · `send.assert_called_once` · `str` |
| 기능 | 배포용 SSH 개인키 연결과 Discord 결과 알림의 순서를 확인한다. 배포 성공, 부분 복구, 실패 원인 노출 방지, 전송 오류 처리를 검증한다. |
