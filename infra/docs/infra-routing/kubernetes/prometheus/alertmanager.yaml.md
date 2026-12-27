# kubernetes/prometheus/alertmanager.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [alertmanager.yaml](../../../../srcs/kubernetes/prometheus/alertmanager.yaml) |
| 시그니처 | `Deployment/obs273-alertmanager` · `Service/obs273-alertmanager` |
| 파라미터 | kube-system, 9093, team5-discord-webhook의 url 키 |
| 호출 | obs273-alertmanager ConfigMap, /-/ready |
| 기능 | 기존 Discord 수신 설정을 읽는 Alertmanager 1개와 내부 Service를 정의한다. |
