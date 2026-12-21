# 이미지 릴리스 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_image_release.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_image_release.py) |
| 시그니처 | `infra/srcs/kubernetes/ci-cd/dispatcher/tests/test_image_release.py::ReleaseTests` |
| 파라미터 | 모의 후보와 앱 응답 |
| 호출 | 로컬 단위 테스트에서 실행한다. |
| 기능 | 성능 하락 요청의 대기·실행·종료와 공통 학습으로의 인계, 잠금 해제 및 재시도, 배포 후보 거부 조건을 검사한다. |

<!-- routing-signature: def receipt() -->
<!-- routing-signature: def application(name) -->
<!-- routing-signature: def deploy(name, *arguments, candidate=..., app=..., states=..., retries=..., lock=..., patch_status=...) -->
<!-- routing-signature: class TrainingStatusTests(unittest.TestCase) -->
<!-- routing-signature: def TrainingStatusTests.setUp(self) -->
<!-- routing-signature: def TrainingStatusTests.test_finished_runs_and_unrelated_work_are_safe(self) -->
<!-- routing-signature: def TrainingStatusTests.test_active_or_unrecognized_runs_without_any_worker_pods(self) -->
<!-- routing-signature: def TrainingStatusTests.test_performance_intake_blocks_release_until_handoff_finishes(self) -->
<!-- routing-signature: def TrainingStatusTests.test_performance_gate_releases_marker_on_busy_and_allows_retry(self) -->
<!-- routing-signature: def TrainingStatusTests.test_outstanding_work_or_pending_replay_trigger(self) -->
<!-- routing-signature: def TrainingStatusTests.test_missing_duplicate_stale_or_unparseable_dag_is_not_idle(self) -->
<!-- routing-signature: def TrainingStatusTests.test_gate_holds_until_scheduler_sees_image_and_commit(self) -->
<!-- routing-signature: def TrainingStatusTests.test_gate_only_stays_closed_for_an_admitted_release(self) -->
<!-- routing-signature: class ReleaseTests(unittest.TestCase) -->
<!-- routing-signature: def ReleaseTests.test_both_interfaces_pass_the_same_pinned_image(self) -->
<!-- routing-signature: def ReleaseTests.test_active_training_expires_without_writes_or_waits_for_idle(self) -->
<!-- routing-signature: def ReleaseTests.test_training_started_during_planning_or_metadata_failed(self) -->
<!-- routing-signature: def ReleaseTests.test_conflicts_and_invalid_wait_do_not_sync(self) -->
<!-- routing-signature: def ReleaseTests.test_bad_image_or_receipt_fails_before_ssh(self) -->
<!-- routing-signature: def ReleaseTests.test_ml_policy_conflicts_stop_before_lock_patch_and_sync(self) -->
<!-- routing-signature: def ReleaseTests.test_block_old_application_overrides_without_removing_them(self) -->
<!-- routing-signature: def ReleaseTests.test_legacy_cutoff_override_never_reaches_sync(self) -->
<!-- routing-signature: def ReleaseTests.test_wrong_source_stops_before_patch(self) -->
<!-- routing-signature: def ReleaseTests.test_existing_patch_guard_and_legacy_override(self) -->
<!-- routing-signature: def ReleaseTests.test_render_changes_only_selected_images_and_worker_commit(self) -->
<!-- routing-signature: def ReleaseTests.test_render_changes_only_selected_images_and_worker_commit.render(root) -->
<!-- routing-signature: def ReleaseTests.test_render_changes_only_selected_images_and_worker_commit.data(key) -->
