# Redis 초기 적재·복구 운영 순서

재생 DB 0의 절차다. 실제 시각 행동 DB 1은 지우지 않는다. Redis 반영의 운영 경로는 정제 Kafka를 읽는 Python 컨슈머이며, Spark 판정·Delta 적재는 유지한다.

## 재생 시작 전

1. 새 재생 실행 ID와 새 체크포인트를 준비하고 생산자·Redis 반영 작업을 멈춘다.
2. 재생 시작 시각을 정한다. bootstrap_redis.py는 그 시각 **미만** 원본만 읽는다.
3. Spark에서 bootstrap_redis.py를 실행한다. 이 작업은 이전 실행의 서빙 키·배치 키를 먼저 정리하고 rec:clock:current의 last_run_id를 새 실행으로 고정한 뒤 초기 적재한다. 재생 시작은 이 작업이 끝난 뒤에만 한다. 원본의 구·신 열 이름은 공통 대응 함수를 사용한다.
4. 내부 상태와 서빙 키, 열린 세션·전체 행동·최근 5개·구매 이력, 시점 배치 피처, 같은 daily_interest 코드의 최근 7일 관심을 채운다.
5. bootstrap-manifest.json이 기록된 뒤 판정·Redis 반영·Delta 작업을 시작한다. Spark 판정은 bootstrap_history에서 사용자별 마지막 순서·세션 ID를 초기 상태로 읽어 월 경계의 열린 세션을 잇는다.

```text
bootstrap_redis.py
  --bootstrap-input /data/2019-Oct.parquet
  --start 2019-11-01T00:00:00Z
  --run-id replay-nov
  --batch-history /state/batch-history
  --feature-definition-version 1
  --session-safety-ttl-seconds 3600
```

run별 /state/split/{run_id} 아래 bootstrap_history, bootstrap-manifest.json, interest-publication.json, batch-publication.json을 체크포인트와 함께 보존한다. 과거 원본의 행을 Kafka에 처리한 것처럼 위치를 만들지 않는다. 첫 재생 행동이 들어온 뒤 실제 원본 토픽 위치로 리비전·처리 위치를 갱신한다.

초기 관심의 available_at은 게시 당시 재생 시계다. 같은 시각에 게시한 값은 조회에서 아직 보이지 않는다. 시계를 1µs 앞당기는 식으로 규칙을 우회하지 않는다. 첫 행동 후 조회 시계가 게시 시각을 지난 요청을 실제 공용 조회 함수로 검사한다.

## 게시 기록

- 관심 목록은 입력 Delta 경로·버전, 집계 마감, 정의 버전, 원래 available_at·generation을 기록한다. 일 배치 CLI의 --snapshot-manifest로 새 게시 기록을 저장할 수 있다.
- 배치 피처는 입력 Delta 경로·버전, 원래 selected_at, 정의 버전을 보존한다. 새로운 배치 피처를 게시한 작업도 이 기록을 함께 갱신해야 한다.
- 복구 시 현재 시각에 새로 사용할 수 있게 된 값을 골라 바꾸지 않는다. 원래 게시 기록을 사용한다. 이 기록은 Redis 안에만 두지 않는다.

## Redis 복구

1. 화면·재생 등 행동 생산자를 일시정지하고 발행 확인을 끝낸다. 화면의 미전송 행동은 ID를 바꾸지 않고 생산자 대기열에 남긴다.
2. Redis 컨슈머를 멈춘다. 행동·정제 토픽의 파티션별 끝 위치를 고정한다. 값은 마지막 offset+1인 **배타적 끝 위치**다.
3. Delta 작업은 고정 위치까지 계속 처리하게 한다. delta-checkpoint의 완료 위치가 두 토픽 끝까지 도달한 뒤 다음 단계로 간다. 미달이면 Redis를 건드리지 않고 실패한다.
4. 재생 시계와 게시 기록을 보존한 상태에서 DB 0의 피처를 비우거나 손실 상태를 확인한다.
5. recover_redis.py로 같은 경계까지 복구한다. 시드와 통과 이력은 정상 쓰기 함수로 반영하고 늦음·중복의 처리 위치도 별도로 복원한다. 전체 행동·브라우저 구매·오늘 관심·배치 및 7일 관심도 재구성한다.
6. 정상/오프라인 기준과 키·조회값을 대조한다. 복구 영수증은 작업이 끝난 뒤 기록된다. 불일치하면 재개하지 않는다.
7. 같은 run_id·토픽에 --redis-recovery 영수증을 넘겨 직접 컨슈머를 재시작한다. 영수증의 새 generation 소비 그룹이 restart_offsets에서 읽고 복구 경계 안의 사본은 반영하지 않는다. Spark 판정 체크포인트는 그대로 잇는다.
8. 대조가 맞으면 생산자를 재개한다. 화면 대기열은 같은 이벤트 ID로 보낸다.

```text
recover_redis.py
  --run-id replay-nov
  --behavior-topic rec_behavior
  --refined-topic rec_behavior_clean
  --behavior-boundary {"0":5,"1":4}
  --boundary {"0":5,"1":4}
  --replay-time 2019-11-01T00:00:05Z
  --batch-history /state/batch-history
  --batch-manifest /state/split/replay-nov/batch-publication.json
  --interest-manifest /state/split/replay-nov/interest-publication.json
  --feature-definition-version 1
  --session-safety-ttl-seconds 600
  --recover-redis /state/split/replay-nov/recovery-001.json
```

위 JSON 인자는 셸에서 하나의 인자로 전달한다. URL·인증·Kafka 주소는 실제 환경의 설정을 사용한다.

구매 예측을 켠 경우 마지막 완료 Redis 배치의 **다음 정제 위치**를 --prediction-completed-offsets로 추가한다. --prediction-topic·--prediction-input-calculator·--prediction-input-version과 배속 표본 설정도 운영값과 같게 쓴다. 범위 앞의 세션 행동과 초기 시드까지 읽어 실제 공용 입력을 계산한다. 첫 구매 뒤에는 요청을 보내지 않는다. 재시도 사본은 같은 요청 식별값을 쓰며 실제 예측 소비자의 중복 제거는 팀 통합에서 확인한다.

## 로컬 시험

verify_data06_recovery_contract.py는 별도 Redis, Kafka 2파티션과 Spark/Delta를 사용한다. 10월 경계 시드, 새 Spark 초기 상태, 정상 직접 반영, 끝 위치 고정·Delta 대기, Redis 삭제·2회 복구를 검사한다. 경계를 확정한 뒤 화면 형식 행동을 실제 Kafka에 보내고 판정·Delta가 진행돼도 이전 경계 복구에 섞이지 않는지, 재개 후 한 번 반영되는지 확인한다. 예측 요청을 Kafka에 쓰기 직전 프로세스를 종료한 뒤 복구·재시도해 요청 누락이 없는지도 검사한다. 실제 공용 피처 조회 결과와 원본·정제 건수도 대조한다. 출력은 실행마다 새 디렉터리를 사용한다.

`--fail prediction-before-publish`는 Redis 작업의 명시적 장애 주입 옵션이다. 예측 요청 생산자의 Kafka 전송 함수 호출 직전에 종료 코드92로 프로세스를 멈춘다. 기본값은 꺼져 있으며 전용 시험에서만 사용한다. 실제 웹 화면·쿠폰 조회는 별도 백엔드 통합 시험이다.

tests/test_recovery_seed_contract.py와 tests/test_online_state_contract.py는 복구 입력 경계와 01 기능 회귀를 검사한다. 팀의 객체 저장소·실제 화면 대기열·API/쿠폰·실제 예측 소비자 검증을 대신하지 않는다.

## Spark 체크포인트 경로 설정

`DATA06_CHECKPOINT_ROOT`가 비어 있으면 기존 `/state/split/{run_id}/{작업별 체크포인트}` 경로를 사용한다. 예를 들어 `/state/checkpoints`로 지정하면 `/state/checkpoints/split/{run_id}/delta-checkpoint`와 `decision-spark-checkpoint`를 사용한다. 피드백은 `feedback/{run_id}/checkpoint`, 예전 단일 작업은 `legacy/{run_id}/checkpoint`로 구분한다.

초기 적재의 시작 검사와 Redis 복구의 Delta 완료 위치 조회도 같은 경로 계산 함수를 사용한다. 따라서 복구 명령에도 실행 작업과 같은 환경변수를 전달한다. Kafka 직접 읽기 Redis 소비자의 진행 위치는 Kafka 소비 그룹에 저장되며 이 Spark 경로 설정과 구분한다.

실행별 `*.location.json`에 선택한 위치를 고정한다. 이미 시작한 실행의 위치를 바꾸거나 기존 체크포인트를 빈 새 경로로 우회하면 거절한다. 새 경로는 새 실행 ID에 적용하거나 검증된 별도 이관 절차를 사용한다. 환경변수 변경만으로 기존 체크포인트 파일을 복사하지 않는다.

2026-12-02 VM의 기본·설정 NFS 경로에서 별도 드라이버 컨테이너로 다시 시작해 Spark query ID·중복 판정 상태·Delta 완료 위치가 이어지는 것을 확인했다. S3 URI의 형식 처리는 준비했지만 S3 접속·권한·커넥터와 강제 장애 뒤 재시작은 별도 검증 대상이다.
