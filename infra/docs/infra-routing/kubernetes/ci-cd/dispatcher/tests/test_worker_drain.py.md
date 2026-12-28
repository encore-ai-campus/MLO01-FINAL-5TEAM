# 워커 작업 마무리 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_worker_drain.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_worker_drain.py) |
| 시그니처 | `class WorkerSelection(unittest.TestCase)` · `def WorkerSelection.setUp(self)` · `def WorkerSelection.test_drain_selects_only_the_replacement_worker(self)` · `def WorkerSelection.test_drain_blocks_an_unready_replacement(self)` · `def Drain.test_evicted_worker_needs_no_resume_command(self)` · `class Drain(unittest.TestCase)` · `def Drain.setUp(self)` · `def Drain.control(self, *args, body)` · `def Drain.test_ack_must_belong_to_exact_pod_and_token(self)` · `def Drain.test_ack_must_belong_to_exact_pod_and_token.finish(_)` · `def Drain.test_timeout_releases_only_owned_request(self)` · `def Drain.test_changed_or_gone_pod_is_not_resumed(self)` · `def Drain.test_release_snapshots_then_drains_all_workers_before_sync(self)` |
| 파라미터 | `self` · `args` · `body` · `_` |
| 호출 | `worker_drain.current` · `Mock` · `Path` · `dict` · `patch.object` · `self.enterContext` · `self.fail` · `self.folder.mkdir` · `self.pod_dir.mkdir` · `tempfile.TemporaryDirectory` · `body.replace` · `self.assertIn` · `str` · `subprocess.check_output` · `ack.write_text` · `request.exists` · `self.assertFalse` · `self.assertRaisesRegex` · `set` · `worker_drain.cleanup` · `worker_drain.verify` · `worker_drain.wait` · `ack.exists` · `ack.write_bytes` · `request.read_bytes` · `self.assertRaises` · `self.assertTrue` · `json.dumps` · `path.write_text` · `self.cd.kube.assert_not_called` · `worker_drain.requested` · `self.assertLess` · `shell.index` |
| 기능 | 준비된 대체 워커만 선택하고, 준비 미완료 시 교체를 차단하며, 퇴거된 이전 워커에는 명령을 보내지 않는지 검증한다. 모의 파드와 임시 신호 파일로 작업 완료 확인, 제한 시간, 파드 교체 감지, 요청 해제와 동기화 순서를 검증한다. |
