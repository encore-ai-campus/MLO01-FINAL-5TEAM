# kubernetes/prometheus/alertmanager-discord.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [alertmanager-discord.yaml](../../../../srcs/kubernetes/prometheus/alertmanager-discord.yaml) |
| 시그니처 | `ConfigMap/obs273-alertmanager-embed` · `ConfigMap/obs273-discord-state` · `ServiceAccount/obs273-discord` · `Role/obs273-discord` · `RoleBinding/obs273-discord` |
| 파라미터 | kube-system, alertmanager.yml, send_resolved=true |
| 호출 | obs273-discord, obs273-discord-state, http://127.0.0.1:9187/alerts |
| 기능 | 워커·시험·구매 성능·데이터 경보를 브리지로만 전달한다. 전용 계정은 상태 ConfigMap 하나만 읽고 수정할 수 있다. |
