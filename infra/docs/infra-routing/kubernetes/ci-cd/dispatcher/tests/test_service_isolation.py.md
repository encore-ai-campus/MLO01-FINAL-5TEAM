# kubernetes/ci-cd/dispatcher/tests/test_service_isolation.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_service_isolation.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_service_isolation.py) |
| 시그니처 | def ProbeTests.test_feedback_root_is_pinned(self) · def ProbeTests.test_bridge_only_reads_reviewed_files(self) · def Isolation.setUp(self) · def Isolation.test_build_32(self) · def Isolation.test_recovery_pair_holds_only_unapproved_service(self) · def Isolation.test_shared_image_partial_receipt(self) · def Isolation.test_wait_and_block(self) · def Isolation.test_argo_wait_is_local(self) · def Isolation.test_scoped_recovery_and_final_receipt(self) · def Isolation.test_recovery_only_changes_failed_path(self) · def ProbeTests.test_training_image_receipt_from_rollout(self) · def ProbeTests.test_watcher_uses_consumer_digest_without_init(self) · def ProbeTests.test_fixed_files(self) · def ProbeTests.test_feedback_hadoop_budget(self) · def ProbeTests.test_remote_diagnostic_redaction(self) |
| 파라미터 | self |
| 호출 | bundle.reviewed_dev · main.select_ready · main.verify_units · main.revert_commit · success.deployed · pending_cd.remember_held · rollout.deployment_images · activity_probe.spark_offsets |
| 기능 | 피드백 경로 누락·중복·변조와 간접 참조를 거부하고 Delta 조회 경로를 확인한다. 전환 기간 미승인 파일은 거부한다. CD 32의 차단 조합, 승인된 부분 배포, 선택 복구와 기록, Redis 감시기와 피드백 조회를 오프라인에서 검사한다. |
