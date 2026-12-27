# kubernetes/prometheus/metrics-services.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [metrics-services.yaml](../../../../srcs/kubernetes/prometheus/metrics-services.yaml) |
| 시그니처 | `Service/obs225-api` · `Service/obs225-worker` · `Service/obs225-redis` |
| 파라미터 | default, app 라벨, 8000, 9108, 9110 |
| 호출 | backend, conversion-request-worker, redis-consumer |
| 기능 | 세 headless Service로 Prometheus DNS 탐색에 사용할 파드 주소를 제공한다. |
