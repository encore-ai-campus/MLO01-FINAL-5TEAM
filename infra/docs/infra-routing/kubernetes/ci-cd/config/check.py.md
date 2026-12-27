# ci-cd/config/check.py

<!-- routing-signature: class ConfigError(ValueError) -->
<!-- routing-signature: def require(condition, message) -->
<!-- routing-signature: def read(path) -->
<!-- routing-signature: def documents(path) -->
<!-- routing-signature: def public_values(data, name) -->
<!-- routing-signature: def app_config(app) -->
<!-- routing-signature: def validate_run(doc, *, resumed=...) -->
<!-- routing-signature: def active_workloads(rules) -->
<!-- routing-signature: def workload(name, rule) -->
<!-- routing-signature: def check_pod(name, rule, pod, maps, secrets, *, gitops=...) -->
<!-- routing-signature: def check_app(name, values, pod, *, root=...) -->
<!-- routing-signature: def check_worker_bindings(kustomization) -->
<!-- routing-signature: def check_airflow(maps) -->
<!-- routing-signature: def check(group, run=..., inventory=...) -->
<!-- routing-signature: def run_patch(name, run) -->
<!-- routing-signature: def main() -->

| 항목 | 내용 |
|---|---|
| 경로 | [check.py](../../../../../srcs/kubernetes/ci-cd/config/check.py) |
| 시그니처 | `def check_app(name, values, pod)` |
| 파라미터 | 검사 그룹과 선택적 재생 설정, Secret 키 목록 |
| 호출 | `web_policy.mode_errors` · contracts.yaml과 Kubernetes 매니페스트 |
| 기능 | Kubernetes 배포 입력과 탐색 플래그·행동 범위·게시 실행 ID 누락과 직접 env 중복을 오프라인에서 검사한다. |
| GitOps 전환 | 렌더링한 외부 ConfigMap 참조와 직접 지정한 환경변수의 충돌을 확인하고 GitOps 원본에서 추천 설정을 읽는다. |
