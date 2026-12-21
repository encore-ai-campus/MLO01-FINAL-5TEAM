# kubernetes/discord-notifier/components.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../srcs/kubernetes/discord-notifier/components.yaml) |
| 시그니처 | `ServiceAccount/team5-discord-notifier` · `ClusterRole/team5-discord-notifier-watch` · `ClusterRoleBinding/team5-discord-notifier-watch` · `Role/team5-discord-notifier-tunnel-log` · `RoleBinding/team5-discord-notifier-tunnel-log` · `ConfigMap/team5-discord-notifier-state` · `Role/team5-discord-notifier-state` · `RoleBinding/team5-discord-notifier-state` · `Deployment/team5-discord-notifier` |
| 파라미터 | `v1` · `kube-system` · `rbac.authorization.k8s.io/v1` · `list` · `watch` · `pods` · `horizontalpodautoscalers` · `default` · `get` · `pods/log` · `patch` · `configmaps` · `apps/v1` · `replicas=1` · `serviceAccountName=team5-discord-notifier` · `notifier` · `requests.cpu=25m` · `requests.memory=64Mi` · `limits.memory=128Mi` |
| 호출 | `team5-discord-notifier-watch` · `team5-discord-notifier` · `team5-discord-notifier-tunnel-log` · `team5-discord-notifier-state` · `python:3.12-slim` · `team5-discord-notifier-code` · `team5-discord-webhook` |
| 기능 | `ServiceAccount/team5-discord-notifier` · `ClusterRole/team5-discord-notifier-watch` · `ClusterRoleBinding/team5-discord-notifier-watch` · `Role/team5-discord-notifier-tunnel-log`의 클러스터 리소스 구성을 정의한다. |
