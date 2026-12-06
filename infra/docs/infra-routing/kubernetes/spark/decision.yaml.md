# Spark 행동 판정

| 항목 | 내용 |
|---|---|
| 경로 | [decision.yaml](../../../../srcs/kubernetes/spark/decision.yaml) |
| 시그니처 | Deployment `spark-decision`, headless Service·ServiceAccount·Role·RoleBinding `decision-driver` |
| 파라미터 | `redis-consumer-run`의 `RUN_ID`, `ACTION_TOPIC`, `REFINED_TOPIC`, `DATA06_REPLAY_SPEED`. 자원 ConfigMap `spark-streaming-resources`, Hadoop 설정 `delta-storage`, Secret `delta-rustfs-credentials`, 공유 PVC `delta-state`, RustFS 체크포인트 루트 `DATA06_CHECKPOINT_ROOT`, 드라이버·실행기의 이미지 다운로드 Secret `team5-dockerhub` (`imagePullSecrets`, `spark.kubernetes.container.image.pullSecrets`) |
| 호출 | `spark-submit --deploy-mode client`로 `/opt/data06/stream.py --stage decision --continuous`를 실행한다. 실행기는 `decision-driver`로 드라이버에 연결한다. |
| 기능 | 원본 Kafka 행동을 판정해 결과를 정제 토픽의 원본 파티션 번호에 발행한다. 실행별 판정 상태와 오프셋은 RustFS, 판정 규칙과 위치 기록은 공유 PVC에 저장한다. |
