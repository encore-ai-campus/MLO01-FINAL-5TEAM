# 이벤트 재생 Job

| 항목 | 내용 |
|---|---|
| 경로 | [job.yaml](../../../../srcs/kubernetes/replay/job.yaml) |
| 시그니처 | `batch/v1 Job` · `event-replay` · 재시도 0회 |
| 파라미터 | ConfigMap `redis-consumer-run`의 `RUN_ID`, `ACTION_TOPIC`, `DATA06_REPLAY_SPEED`. PVC `delta-state`의 `releases/<RUN_ID>/workload.parquet`, Kafka 브로커 주소. CPU 1개, 메모리 256Mi 요청, 이미지 다운로드 Secret `team5-dockerhub` |
| 호출 | `python3 -u -m reco.replay_parquet /input/events.parquet`에 `--kafka-bootstrap`, `--kafka-topic`, `--kafka-user-key`, `--kafka-in-flight 256`을 전달한다. |
| 기능 | 수동 생성 시 입력 파일을 읽기 전용으로 열고, 설정된 배속으로 행동 이벤트를 사용자 ID 키와 함께 원본 Kafka 토픽에 보낸다. 전달 확인을 마치면 종료한다. |
