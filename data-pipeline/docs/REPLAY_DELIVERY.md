# Kafka 장애 뒤 재생 이어가기

긴 재생은 `DATA06_REPLAY_PROGRESS_TOPIC`을 지정하는 트랜잭션 모드를 사용한다.
행동 묶음과 마지막 원본 위치를 같은 Kafka 트랜잭션으로 커밋한다. 새 프로세스는
같은 실행 ID의 트랜잭션 생산자를 초기화해 이전 생산자를 차단한 뒤,
`read_committed`로 마지막 커서를 읽어 그 다음 원본 행부터 재생한다.

## 설정

| 항목 | 값 |
|---|---|
| `DATA06_REPLAY_PROGRESS_TOPIC` | 실행별 전용 진행 토픽. 미설정 시 기존 전송 경로이며 중간 재개 보장 없음 |
| 진행 토픽 | 1파티션, 팀 환경 복제 3, `min.insync.replicas=2`, `cleanup.policy=compact`, `message.timestamp.type=LogAppendTime` |
| `DATA06_REPLAY_DELIVERY_TIMEOUT_MS` | 기본 `120000` |
| 요청 제한 시간 | 기본 30000ms (`--kafka-request-timeout-ms`) |
| 실패 후 대기 | 기본 2초 (`--kafka-retry-backoff-seconds`) |
| 묶음 크기 | `--kafka-in-flight`, 공통 시작 스크립트는 256 |
| 생산자 | `acks=all`, idempotence, 실행별 고정 transactional ID |

원본 Parquet의 SHA-256, 실행 키, 행동·진행 토픽, 사용자 키 방식, 배속,
시작·끝 시각, 최대 건수, ID 보존 기간을 진행 기록에 고정한다.
달라진 입력으로 기존 실행을 이어갈 수 없다. SHA-256 계산 시간도 시작 준비 시간에 포함한다.

```bash
export DATA06_REPLAY_PROGRESS_TOPIC="${RUN_ID}-replay-progress"
export DATA06_REPLAY_DELIVERY_TIMEOUT_MS=120000
bash scripts/start_long_replay.sh
```

진행 토픽은 자동 생성하지 않는다. 인프라의 Kafka 토픽 준비 단계에서 만들고 설정을 조회한다.
Kafka 구성 변경이나 `acks`·복제·최소 동기 사본 수 완화는 하지 않는다.
Job에는 `restartPolicy: Never`, 예를 들어 `backoffLimit: 3`을 두어 프로세스·노드 종료도 재시도한다.
재시도 때 실행 ID, 입력, 토픽, 인자는 유지한다. 새 실행 ID를 생성하면 이어 재생이 아니다.
이 문서의 Job 설정은 적용 안내이며, 공용 인프라 YAML을 이 변경에서 수정하지 않는다.

## 실패와 확인 위치

- 전송 제한 시간이 지나면 묶음을 중단하고 같은 이벤트 ID로 다시 시도한다.
- 커밋 응답 시간 초과는 커밋 성공 여부가 불명확하므로 **커밋 요청만** 재시도한다.
- 프로세스가 종료되면 다음 프로세스가 Kafka 진행 기록을 다시 읽는다. 로컬 파일에 의존하지 않는다.
- 확인 위치는 원본 시각·파일명·행 순번이다. 같은 초의 다음 행을 빠뜨리지 않는다.
- Redis 날짜 경계 기록 전에 죽어도 확인 커서의 날짜부터 경계를 다시 검사한다.
- 전송 대기 중 재생 시각은 멈추지만 Redis 잠금 갱신 스레드는 동작한다.
- 인증·잘못된 설정·생산자 fencing 같은 치명 오류를 무한 재시도하지 않는다.
- 운영자 중지는 원본 전체 완료로 기록하지 않는다.

행동을 읽는 Spark·독립 백업·측정 소비자는 논리 이벤트 대조에 `read_committed`를 사용한다.
중단된 트랜잭션의 물리 사본과 제어 레코드가 Kafka 오프셋에 남을 수 있으므로,
오프셋 차이를 처리 이벤트 건수로 사용하지 않는다. 커밋된 이벤트 ID와 고유 건수를 대조한다.
현재 Spark 행동·Delta 입력은 `read_committed`를 사용한다.

## 시험 범위

전용 로컬 및 VM 브로커를 45초 정지하는 시험과, 생산자 강제 종료 후 같은 실행 재기동 시험을 수행한다.
테스트의 전송 제한 시간은 재시도 경로를 강제하기 위해 6000ms로 낮춘다.
실제 공용 Kafka 브로커·진행 중인 재생·다른 담당 배포는 정지하지 않는다.
시험용 단일 브로커 결과는 팀의 복제 3·최소 동기 사본 2 구성의 장애 시험을 대신하지 않는다.
