# kubernetes/ci-cd/dispatcher/tests/test_mlflow_handover.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_mlflow_handover.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_mlflow_handover.py) |
| 시그니처 | `def fixture()` · `def owner(kind, uid)` · `def inventory(rendered)` · `def proof(snapshot)` · `class Handover(unittest.TestCase)` · `def Handover.setUp(self)` · `def Handover.cli(self, action, evidence=...)` · `def Handover.snapshot(self)` · `def Handover.replace(self)` · `def Handover.test_first_sync_is_review_only(self)` · `def Handover.test_preflight_only_for_manual_main_without_an_active_operation(self)` · `def Handover.test_drift_is_blocking(self)` · `def Handover.test_runtime_owner_and_digest_required(self)` · `def Handover.test_preflight_requires_all_proofs(self)` · `def Handover.test_activation_and_stale_readback(self)` · `def Handover.test_recovery_bound_to_candidate_and_exact_base(self)` · `def Handover.test_tracking_unreadable_or_busy(self)` · `def Handover.test_health_alone_is_not_a_store_check(self)` |
| 파라미터 | `self` · `rendered` · `action` · `evidence` · `snapshot` |
| 호출 | `cutover.main` · `rollout.require_recovery` · `activity_probe.tracking_idle` · `service_probe.mlflow` |
| 기능 | 합성 입력으로 수동 상태와 자동화 전환, 서비스 연결, 유휴 판정, 저장소 응답, 복구 조합을 검사한다. |
