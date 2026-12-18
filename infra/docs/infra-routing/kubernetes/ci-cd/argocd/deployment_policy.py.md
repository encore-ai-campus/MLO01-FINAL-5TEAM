# 서비스별 배포 허용·대기·차단

| 항목 | 내용 |
|---|---|
| 경로 | [deployment_policy.py](../../../../../srcs/kubernetes/ci-cd/argocd/deployment_policy.py) |
| 시그니처 | `class Rule` · `def decide(rule, facts)` · `def targets(plan)` · `def evaluate(plan, observations)` |
| 파라미터 | `rule` · `facts` · `plan` · `observations` |
| 호출 | `Rule` · `blocked.append` · `dict` · `facts.get` · `type` · `waiting.append` · `RULES.get` · `ValueError` · `plan.get` · `decide` · `decisions.append` · `excluded.items` · `observations.get` · `selected.items` · `services.values` · `targets` |
| 기능 | 검증된 배포 계획에서 동기화 대상과 제외 대상을 나누고, 서비스와 공통 잠금별 증거를 평가한다. 대상 중 차단, 대기, 허용 순으로 우선하며 대상이 없으면 SKIP을 반환한다. |
