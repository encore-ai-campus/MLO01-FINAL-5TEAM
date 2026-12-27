# kubernetes/prometheus/alertmanager.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [alertmanager.yaml](../../../../srcs/kubernetes/prometheus/alertmanager.yaml) |
| 시그니처 | `Deployment/obs273-alertmanager` · `Service/obs273-alertmanager` |
| 파라미터 | kube-system, 9093, 9187, 단일 복제본, Recreate |
| 호출 | obs273-alertmanager-embed, obs273-discord, obs273-discord-cards, team5-discord-webhook |
| 기능 | Alertmanager와 discord-bridge를 한 파드에서 실행한다. Discord Secret은 브리지에만 마운트한다. |
