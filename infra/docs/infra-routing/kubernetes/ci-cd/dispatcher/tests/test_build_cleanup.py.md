# 야간 정리 오프라인 검증

| 항목 | 내용 |
|---|---|
| 경로 | [test_build_cleanup.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_build_cleanup.py) |
| 시그니처 | `def digest(n)` · `def image(n)` · `def pods(*items)` · `def pod(name='agent', phase='Running')` · `class Gate` · `def Gate.setUp(self)` · `def Gate.test_idle_creates_only_pinned_daily_job(self)` · `def Gate.test_skip_active_pending_terminating_and_new_ci(self)` · `def Gate.test_stale_or_duplicate_schedule(self)` · `def Gate.test_damaged_or_missing_receipts_stop_before_submission(self)` · `def Gate.test_inventory_failure_stops_submission(self)` · `class Rotation` · `def Rotation.setUp(self)` · `def Rotation.respond(self, path, method='GET')` · `def Rotation.test_preserve_two_recent_and_pinned_delete_only_matching_aliases(self)` · `def Rotation.test_age_ties_and_other_repositories(self)` · `def Rotation.test_unpublished_mismatch_and_stopped_container_are_kept(self)` · `def Rotation.test_unknown_alias_or_label_keeps_entire_group(self)` · `def Rotation.test_registry_error_aborts_without_cache_prune(self)` · `def Rotation.test_active_daemon_wrong_disk_and_missing_pins(self)` · `def Rotation.test_alias_race_aborts(self)` · `class Manifests` · `def Manifests.test_scheduling_and_mutual_exclusion(self)` · `def Manifests.test_no_service_deployment_selected(self)` · `def Manifests.test_render_and_access(self)` |
| 파라미터 | self, n, items, name, phase, path, method |
| 호출 | unittest, launch, prune, kubectl kustomize, detect_changes.plan |
| 기능 | 예약 중복 및 실행 경합, 이미지 보존과 API 실패, Kustomize 구성과 서비스 배포 제외를 검사한다. |
