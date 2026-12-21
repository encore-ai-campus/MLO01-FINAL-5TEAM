# kubernetes/ci-cd/dispatcher/tests/test_gitops_cutover.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_gitops_cutover.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_gitops_cutover.py) |
| 시그니처 | `def Cutover.test_reviewed_legacy_apps_only_transition_to_manual_comparison(self)` · `def Cutover.test_reviewed_legacy_apps_only_transition_to_manual_comparison.plan(action, digest=..., revision=...)` · `def Cutover.test_unknown_or_active_application_cannot_be_reconciled(self)` · `<module>` · `class Cutover(unittest.TestCase)` · `def Cutover.setUpClass(cls)` · `def Cutover.snapshot(self, manifest)` · `def Cutover.test_repository_generator(self)` · `def Cutover.test_staged_then_enabled_one_application_at_a_time(self)` · `def Cutover.test_source_transition_never_includes_sync(self)` · `def Cutover.test_block_unverified_connection_or_status(self)` · `def Cutover.test_duplicate_incomplete_or_conflicting_ownership(self)` |
| 파라미터 | 합성 Application 목록, 저장소 연결 상태, 모의 토큰 파일, GitOps SHA |
| 호출 | `gitops_cutover.repository`, `gitops_cutover.registrations`, `gitops_cutover.inventory`, `gitops_cutover.operation`, `kubectl kustomize`, `release.gitops_source` |
| 기능 | 기존 앱 네 개의 고정 SHA 전환과 자동 동기화 분리, 검토 뒤 변경 및 진행 중인 앱 차단을 확인한다. 임시 폴더에서 저장소 등록 구성을 렌더링하고 앱 14개의 수동 비교와 활성화 분리, 불일치 및 중복 소유 차단을 검사한다. |
