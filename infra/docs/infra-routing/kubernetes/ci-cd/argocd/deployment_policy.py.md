# 서비스별 배포 허용·대기·차단

| 항목 | 내용 |
|---|---|
| 경로 | [deployment_policy.py](../../../../../srcs/kubernetes/ci-cd/argocd/deployment_policy.py) |
| 시그니처 | `def backend_revision()` · `def configured_apps(raw)` · `def image_apps()` · `def validate_image_scope(plan, selected)` · `def gitops_targets(streams)` · `def require_cutover(plan, app, item)` · `class Rule` · `def lock_rule(scopes)` · `def decide(rule, facts)` · `def targets(plan)` · `def evaluate(plan, observations)` |
| 파라미터 | `scopes` · `rule` · `facts` · `plan` · `observations` |
| 호출 | gitops_targets · require_cutover · `Rule` · `release_lock.activity_fields` · `blocked.append` · `dict` · `facts.get` · `type` · `waiting.append` · `RULES.get` · `ValueError` · `plan.get` · `decide` · `decisions.append` · `excluded.items` · `lock_rule` · `observations.get` · `release_lock.scopes_for` · `selected.items` · `services.values` · `targets` |
| 기능 | Jenkins 이미지 허용 목록을 검증하고 Cloudflare와 Operator를 자동 대상에서 제외한다. 백엔드 전용 커밋과 설정 전용 승인 범위를 구분한다. 배포할 앱과 각 이미지 대상의 소유 관계를 검사하고 hold-cutover 대상은 승인·잠금·배포에서 제외한다. 프론트·백엔드의 배포에는 config_env_clear가 참이어야 한다. Airflow 앱과 일 배치 제어 템플릿에 runtime_ok, output_ok, env_current를 요구한다. 서비스와 잠금 별 조건으로 허용·대기·차단을 판정한다. 워커는 단일 복제본, 정상 저장소 또는 Kafka 상태 및 작업 마무리 지원을 확인한다. 스트리밍은 writer_topology_ok를 필수로 요구한다. |

live-decision은 명시적 앱 허용과 스트리밍 허용, 저널 증빙, 재생 중지 및 무지연 조건이 필요하다.
