# Redis DB 0 데이터 손실 복구

`recover-lost-db0.py`는 승인한 복구 경계를 받아 새 Redis 실행의 DB 0이 비어 있는 경우에 Kafka·Delta 경계까지 데이터를 재구성한다. 재구성 결과는 외부 기대값과 대조하고, 일치하면 현재 Redis 실행의 복구 완료 표시를 쓴다.

On-Premises Kubernetes의 `redis-db0-recovery` CronJob은 매분 `/state/recovery/active/rebuild-db0.json`을 확인한다. 승인 계획이 없거나 기존 Redis 실행이 유지되거나 DB 0에 키가 있으면 이번 실행을 종료한다. 현재 재생 ID와 토픽, 계획의 `valid_until_utc`가 일치할 때만 재적재를 시작한다. 복구 후 시계는 승인한 재생 시각에서 일시 정지 상태로 복원된다.

확인 파드는 CPU 50m, 메모리 64Mi를 요청한다. 계획이 없으면 셸에서 종료한다. 계획이 있으면 기존 `--probe`가 승인 조건과 Redis 상태를 확인한다. 통과한 경우에만 실행이 중지된 `redis-db0-rebuild-template`에서 Job 명세를 읽어 `redis-db0-rebuild` Job을 만든다. 템플릿은 항상 `suspend: true`로 유지한다.

복구 Job은 CPU 400m, 메모리 2150Mi를 요청하고 2600Mi로 제한한다. 계획 사본의 SHA-256을 대조한 뒤 승인 조건과 Redis 상태를 다시 확인한다. 같은 이름의 Job이 남아 있으면 중복 생성을 건너뛴다. 완료 또는 실패 60초 후 정리 대상이 되며 다음 확인 때 조건이 유지되면 다시 시도할 수 있다. 실패 조사 시 Job 로그를 바로 확보한다.

`redis-db0-probe` 계정은 default에서 지정된 CronJob 조회와 Job 생성 권한을 갖는다. Kubernetes RBAC의 생성 권한은 특정 Job 이름으로 제한되지 않으므로 배포 전에 네임스페이스의 승인 정책을 검토한다. 복구 Job에는 API 토큰을 마운트하지 않는다. 복구 파드의 RustFS 키는 확인 파드에 제공하지 않는다.

기존 버전에서 전환할 때 실행 중인 복구가 없는지 먼저 확인한다. 기존 CronJob을 일시 중지하고 기존 Job 종료를 확인한 뒤 이 디렉터리를 Kustomize로 함께 적용한다. 확인 파드의 64Mi는 초기 요청값이다. 실제 승인 계획으로 메모리 최대치와 55초 확인 제한, 240초 복구 제한을 별도로 검증한다.

Spark 파드에는 기존 Delta 적재기와 같은 RustFS 접근 설정 및 읽기 전용 상태 볼륨을 연결한다. `DATA06_REDIS_URL`로 복구 대상을 지정한다. 입력 계획의 `approval`에는 쓰기 중단 확인, 이전 Redis 실행 ID, 읽을 Delta 버전, Kafka 행동 경계, 독립 기준에서 만든 기대 키와 값을 넣는다. 계획에는 정제 토픽 경계, 재생 시각, 세션 TTL, 필요한 배치·관심 게시 기록과 세션 정리 경계를 함께 넣는다.

```sh
spark-submit /opt/redis-recovery/recover-lost-db0.py \
  --plan /recovery/approved-db0.json \
  --receipt /recovery-results/db0-rebuild.json
```

준비된 작업은 Redis 실행이 바뀔 때까지 기다린다. 검증 실패나 중간 종료 시 완료 표시를 게시하지 않는다. DB 0에 기존 키가 있는 경우에는 기존 데이터 보존 상태를 먼저 확인한다. 이 복구 작업은 DB 1에 쓰거나 구매 예측 Kafka 요청을 다시 발행하지 않는다.

2026-12-11 격리 시험에서 저장 파일에서 DB 0을 잃은 상태를 재현했다. 기존 클러스터 RustFS의 Delta 버전 52를 사용했고, 정제 Kafka의 세션 정리 경계를 함께 적용했다. DB 1의 확인용 키도 유지됐다. 운영에는 CronJob을 배포했다. 운영 공용 Redis에서의 데이터 손실 복구와 그 이후 실제 추천 API 응답은 아직 검증하지 않았다.
