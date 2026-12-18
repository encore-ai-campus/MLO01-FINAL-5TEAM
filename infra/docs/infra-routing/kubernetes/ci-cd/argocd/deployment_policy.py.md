# 서비스별 배포 허용·대기·차단

| 항목 | 내용 |
|---|---|
| 경로 | [deployment_policy.py](../../../../../srcs/kubernetes/ci-cd/argocd/deployment_policy.py) |
| 시그니처 | `class Rule` · `def lock_rule(scopes)` · `def decide(rule, facts)` · `def targets(plan)` · `def evaluate(plan, observations)` |
| 파라미터 | `scopes` · `rule` · `facts` · `plan` · `observations` |
| 호출 | `Rule` · `release_lock.activity_fields` · `blocked.append` · `dict` · `facts.get` · `type` · `waiting.append` · `RULES.get` · `ValueError` · `plan.get` · `decide` · `decisions.append` · `excluded.items` · `lock_rule` · `observations.get` · `release_lock.scopes_for` · `selected.items` · `services.values` · `targets` |
| 기능 | 검증된 배포 계획에서 대상을 분리한다. 서비스와 대상에 필요한 잠금별로 관측값을 평가하고 차단, 대기, 허용 순으로 적용한다. |
