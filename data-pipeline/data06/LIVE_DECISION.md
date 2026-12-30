# 실시간 행동 판정 전환

consumer 이미지의 전용 명령은 `python3 -u /opt/data06/live_decision.py`이다.
Spark의 Python 판정 규칙과 Row를 재사용하며 JVM이나 SparkSession을 시작하지 않는다.
기존 재생 판정, Delta, Redis 소비자는 각자 기존 명령으로 유지한다.
이 PR만 병합해서는 공용 경로가 전환되지 않는다.

## 준비

- 기존 실시간 RUN_ID, KAFKA_BOOTSTRAP_SERVERS, ACTION_TOPIC=rec_behavior_live,
  REFINED_TOPIC=rec_behavior_live_clean, DATA06_DECISION_ID_RETENTION_SECONDS(기본 10800)를 유지한다.
- LIVE_STATE_TOPIC은 이 실행 전용 live-judge- 접두사의 1파티션 토픽이다.
  cleanup.policy=compact, 운영 복제 3, 최소 ISR 2를 권장한다. 첫 기동 전에 생성한다.
  원본과 정제 파티션 수는 같아야 한다. 원본은 트랜잭션 제어 레코드 없이 연속 위치여야 한다.
- 주체에 세 토픽 Describe, 원본 및 정제 Read, 정제 Write, 상태 토픽 Read/Write/DescribeConfigs,
  그룹 live-judge-rec_behavior_live 및 해당 이름의 transactional.id 사용 권한을 준비한다.
  하위 소비자는 read_committed 필수다. DB 1과 기존 Redis 그룹을 유지한다.
- 한 인스턴스만 판정한다. 같은 환경의 두 번째 인스턴스는 상태 토픽 파티션을 넘겨받을 때까지 대기한다.
  상태 토픽의 cursor가 원본 처리 위치다. Kafka 그룹 lag 대신 원본 끝 위치와 cursor를 비교한다.
  판정, 변경 상태, 다음 위치를 한 트랜잭션으로 기록하고 오류 시 메모리를 폐기한다.

## 기존 Spark에서 인계

1. 사전 검증 후 실시간 발행을 잠시 차단하고 기존 실시간 판정과 Redis의 적체가 0인지 확인한다.
   Spark의 마지막 완료 배치 원본 끝 위치를 파티션별로 보관한다. 실시간 Spark 판정만 중지한다.
   기존 체크포인트는 보존한다. 두 판정기를 동시에 쓰면 중복된다.
2. 최초 실행에만 `--handoff '{"0":12,"1":8}'`처럼 실제 전체 파티션의 다음 위치를 지정한다.
   예시 숫자를 운영에 사용하지 않는다. 정제 이력을 0부터 읽어 판정과 세션을 대조하고 재발행 없이 상태를 만든다.
   원본과 정제 끝 위치 불일치, 이력 절단, 사본, 세션 차이가 있으면 중단한다.
   이때 임의 위치로 건너뛰거나 토픽을 비우지 않는다. 이력 크기가 단일 초기 트랜잭션 한도를 넘으면 전환을 보류한다.
3. LIVE_READY 위치 확인 후 실시간 소량 입력으로 LIVE_COMMITTED, 정제 원본 위치 유일성,
   Redis DB 1 상태와 지연을 확인한다. 새 입력 전에는 기존 Spark로 복귀할 수 있다.
   새 입력을 쓴 뒤에는 기존 Spark를 그대로 재시작하지 않는다. 발행을 멈추고 경계를 다시 대조한다.
4. 이후 같은 실행은 같은 상태 토픽에서 복원한다. 새 상태 토픽으로 임의 교체하지 않는다.
   공용 전환 전 별도 VM에서 실제 인계 가능 여부, 장시간 메모리, 장애 전환 시간과 부하를 확인한다.

## 격리 시험

외부와 분리한 Docker 내부 네트워크에 비어 있는 단일 Kafka(judge359-broker:9092, 트랜잭션 활성화)와
Redis(judge359-redis:6379)를 준비한다. consumer 이미지에 tests/smoke_live_decision.py를 읽기 전용으로
마운트해 python으로 실행한다. --steady를 추가하면 장애 시험 후 1.25초 간격 180건을 더 검사한다.
운영에서 실행하지 않는다.
