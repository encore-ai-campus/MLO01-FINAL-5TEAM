# 변경 경로별 빌드와 배포 계획 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_plan_regression.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_plan_regression.py) |
| 시그니처 | `class PlanRegression(unittest.TestCase)` · `def PlanRegression.setUp(self)` · `def PlanRegression.git(self, *args)` · `def PlanRegression.commit(self, *paths)` · `def PlanRegression.prepare(self, *paths, full=...)` · `def PlanRegression.assert_flow(self, plan, jobs, *, feedback=..., manifests=..., manual=..., streams=..., profile=...)` · `def PlanRegression.test_committed_paths_through_release(self)` · `def PlanRegression.test_manifests_only_keep_operator_manual(self)` · `def PlanRegression.test_full_release_and_feedback_activation(self)` · `def PlanRegression.test_unmapped_input_blocks_candidate_even_with_receipts(self)` |
| 파라미터 | 임시 Git 저장소의 변경 경로, 전체 빌드 여부, 피드백 매니페스트 유무, 스트리밍 허용 여부와 Spark 프로필 |
| 호출 | [ci.prepare · ci.candidate](../ci.py.md) → [release.build_plan](../../argocd/release.py.md) |
| 기능 | 워커 단독 변경부터 배포 계획까지 확인한다. 10개 파이프라인의 태그와 모의 digest, 공유 이미지 대상, 앱 순서와 배포 보류 조건을 고정된 기대값과 대조한다. 미등록 경로가 포함되면 후보 생성을 차단하는지 검사한다. |

기존 일 배치 실행 파일과 data09 원본 및 공통 daily_interest.py의 빌드 범위를 구분한다.
