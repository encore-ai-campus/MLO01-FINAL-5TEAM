# Kafka → Delta 적재

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/delta/deployment.yaml) |
| 시그니처 | `Deployment/delta-loader`, headless `Service/delta-driver`, `ServiceAccount/delta-driver`, `Role/delta-driver`, `RoleBinding/delta-driver` |
| 파라미터 | ConfigMap `redis-consumer-run`, `spark-streaming-resources`, `delta-storage`, Secret `delta-rustfs-credentials`, PVC `delta-state`, 드라이버 요청량 CPU 1250m·메모리 4Gi와 메모리 상한 5Gi, 드라이버·실행기의 이미지 다운로드 Secret `team5-dockerhub` (`imagePullSecrets`, `spark.kubernetes.container.image.pullSecrets`) |
| 호출 | `spark-submit --deploy-mode client /opt/data06/stream.py --stage delta --continuous` |
| 기능 | 드라이버가 실행기 2개를 생성하고 외부 Kafka의 원본·정제 토픽에서 읽은 행동과 세션 피처를 Delta에 기록한다. |
