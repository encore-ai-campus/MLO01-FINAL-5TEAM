# kubernetes/prometheus/data-alerts/components.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../../srcs/kubernetes/prometheus/data-alerts/components.yaml) |
| 시그니처 | `Deployment/data-alerts` · `ConfigMap/data-alerts-published` |
| 파라미터 | default, /policy, /reports, /published |
| 호출 | data-alerts-policy, data-alerts-published, delta-state |
| 기능 | 게시본을 관찰하고 일 마감 품질 파일을 읽는 평가기를 배포한다. 게시 데이터는 초기화하지 않는다. |
