# test_failback.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_pg_failback/files/test_failback.py](../../../../../../srcs/ansible/roles/cloud_pg_failback/files/test_failback.py) |
| 시그니처 | `class ReturnTests(unittest.TestCase)`, `def ReturnTests.setUp(self)`, `def ReturnTests.wait_window(self)`, `def ReturnTests.test_stable_once_and_cooldown(self)`, `def ReturnTests.test_backup_holds_lock(self)`, `def ReturnTests.test_backup_checks(self)`, `def ReturnTests.test_replication_break_resets_window(self)`, `def ReturnTests.test_no_stale_observations(self)`, `def ReturnTests.test_no_unhealthy_or_unmanaged_target(self)`, `def ReturnTests.test_preferred_already_leading(self)`, `def ReturnTests.test_recheck_before_switch(self)` |
| 파라미터 | self |
| 호출 | fb.probe, fb.evaluate, patch |
| 기능 | 복귀 시점, 재시도 제한, 백업 잠금, 상태 변경과 전환 직전 재검사를 모의 검증한다. |
