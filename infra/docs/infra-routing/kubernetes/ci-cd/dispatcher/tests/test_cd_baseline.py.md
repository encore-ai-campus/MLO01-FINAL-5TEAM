# CD 최초 기록 보호 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_cd_baseline.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_cd_baseline.py) |
| 시그니처 | `def BaselineTest.web_pair(self, live=...)` · `def BaselineTest.test_web_pair_adopts_only_observed_images(self)` · `def BaselineTest.test_web_pending_newer_ci_is_not_hidden_by_inventory_time(self)` · `def BaselineTest.test_web_refuses_incomplete_or_drifted_pair(self)` · `def BaselineTest.test_web_requires_a_unique_dev_ancestor_and_correct_image(self)` · `class BaselineTest(unittest.TestCase)` · `def BaselineTest.test_changed_plan_or_ci_or_main.changed()` · `def BaselineTest.setUp(self)` · `def BaselineTest.execute(self, mode=..., ref=...)` · `def BaselineTest.test_preview_record_and_recheck(self)` · `def BaselineTest.test_old_source_zero_and_pending(self)` · `def BaselineTest.test_changed_plan_or_ci_or_main(self)` · `def BaselineTest.test_streams_and_unpublished(self)` · `def BaselineTest.test_runtime_image_ids_without_exec(self)` · `def BaselineTest.test_template_and_training(self)` · `def BaselineTest.test_manual_only(self)` |
| 파라미터 | self, mode, ref, live |
| 호출 | b.initialize · b.verify · success.update · success.undeployed |
| 기능 | 두 앱의 최초 인수, 신규 CI 후보 보존, 미게시 상태·중복 커밋 접두사·앱 교체·digest 불일치 차단을 임시 경로에서 확인한다. 기준 기록의 모의 파드에 실행 단계와 준비 조건을 함께 명시한다. 기존 ReplicaSet 소유 관계까지 포함해 파드 내부 명령 없이 이미지 일치를 확인한다. 오프라인 임시 볼륨에서 불일치 제외, 빈 결과 차단, 경쟁 변경 및 재실행 보호를 확인한다. |
