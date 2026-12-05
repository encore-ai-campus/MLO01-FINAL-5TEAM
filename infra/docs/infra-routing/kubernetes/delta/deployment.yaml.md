# Kafka → Delta 적재

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/delta/deployment.yaml) |
| 시그니처 | Deployment `delta-loader`, headless Service·ServiceAccount·Role·RoleBinding `delta-driver` |
| 파라미터 | ConfigMap `redis-consumer-run`, `spark-streaming-resources`, `delta-storage`, Secret `delta-rustfs-credentials`, PVC `delta-state` |
| 호출 | `spark-submit --deploy-mode client /opt/data06/stream.py --stage delta --continuous` |
| 기능 | 드라이버가 실행기 2개를 생성하고 외부 Kafka의 원본·정제 토픽에서 읽은 행동과 세션 피처를 Delta에 기록한다. |
