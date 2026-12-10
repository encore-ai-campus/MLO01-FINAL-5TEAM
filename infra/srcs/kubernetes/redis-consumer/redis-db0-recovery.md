# Redis DB 0 데이터 손실 복구

`recover-lost-db0.py`는 승인한 복구 경계를 받아 새 Redis 실행의 DB 0이 비어 있는 경우에 Kafka·Delta 경계까지 데이터를 재구성한다. 재구성 결과는 외부 기대값과 대조하고, 일치하면 현재 Redis 실행의 복구 완료 표시를 쓴다.

On-Premises Kubernetes의 `redis-db0-recovery` CronJob은 매분 `/state/recovery/active/rebuild-db0.json`을 확인한다. 승인 계획이 없거나 기존 Redis 실행이 유지되거나 DB 0에 키가 있으면 이번 실행을 종료한다. 현재 재생 ID와 토픽, 계획의 `valid_until_utc`가 일치할 때만 재적재를 시작한다. 복구 후 시계는 승인한 재생 시각에서 일시 정지 상태로 복원된다.

Spark 파드에는 기존 Delta 적재기와 같은 RustFS 접근 설정 및 읽기 전용 상태 볼륨을 연결한다. `DATA06_REDIS_URL`로 복구 대상을 지정한다. 입력 계획의 `approval`에는 쓰기 중단 확인, 이전 Redis 실행 ID, 읽을 Delta 버전, Kafka 행동 경계, 독립 기준에서 만든 기대 키와 값을 넣는다. 계획에는 정제 토픽 경계, 재생 시각, 세션 TTL, 필요한 배치·관심 게시 기록과 세션 정리 경계를 함께 넣는다.

```sh
spark-submit /opt/redis-recovery/recover-lost-db0.py \
  --plan /recovery/approved-db0.json \
  --receipt /recovery-results/db0-rebuild.json
```

준비된 작업은 Redis 실행이 바뀔 때까지 기다린다. 검증 실패나 중간 종료 시 완료 표시를 게시하지 않는다. DB 0에 기존 키가 있는 경우에는 기존 데이터 보존 상태를 먼저 확인한다. 이 복구 작업은 DB 1에 쓰거나 구매 예측 Kafka 요청을 다시 발행하지 않는다.

2026-12-11 격리 시험에서 저장 파일에서 DB 0을 잃은 상태를 재현했다. 기존 클러스터 RustFS의 Delta 버전 52를 사용했고, 정제 Kafka의 세션 정리 경계를 함께 적용했다. DB 1의 확인용 키도 유지됐다. 운영에는 CronJob을 배포했다. 운영 공용 Redis에서의 데이터 손실 복구와 그 이후 실제 추천 API 응답은 아직 검증하지 않았다.
