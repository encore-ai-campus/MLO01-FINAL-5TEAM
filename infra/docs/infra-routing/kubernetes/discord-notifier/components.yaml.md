# kubernetes/discord-notifier/components.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../srcs/kubernetes/discord-notifier/components.yaml) |
| 시그니처 | `ServiceAccount/team5-discord-notifier` · `ClusterRole/team5-discord-notifier-watch` · `ClusterRoleBinding/team5-discord-notifier-watch` · `Role/team5-discord-notifier-tunnel-log` · `RoleBinding/team5-discord-notifier-tunnel-log` · `ConfigMap/team5-discord-notifier-state` · `Role/team5-discord-notifier-state` · `RoleBinding/team5-discord-notifier-state` · `Deployment/team5-discord-notifier` |
| 파라미터 | kube-system, team5-discord-notifier |
| 호출 | `team5-discord-notifier-watch` · `team5-discord-notifier` · `team5-discord-notifier-tunnel-log` · `team5-discord-notifier-state` · `python:3.12-slim` · `team5-discord-notifier-code` · `team5-discord-webhook` |
| 기능 | 파드와 HPA 변화를 조회하고 터널 로그를 읽는 계정과 배포를 정의한다. 알림 대기 상태는 team5-discord-notifier-state에 남긴다. |
