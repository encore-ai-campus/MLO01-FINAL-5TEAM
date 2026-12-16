# Redis 초기 적재·복구 운영 순서

재생 DB 0의 절차다. 실제 시각 행동 DB 1은 지우지 않는다. Redis 반영의 운영 경로는 정제 Kafka를 읽는 Python 컨슈머이며, Spark 판정·Delta 적재는 유지한다.

## Redis 기동 후 완료 표시 — 온라인 피처 읽기 계약 4.1

키는 두 논리 DB 각각의 `rec:redis:recovered`(Hash)이며 공유 필드는 정확히 세 개다.

| 필드 | 값 |
|---|---|
| redis_run_id | 점검 당시 `INFO server`의 `run_id` |
| checked_at | 실제 점검 시각, UTC ISO 8601 |
| replay_run_id | 점검한 재생 실행 ID, 재생 없음은 빈 문자열 |

저장 파일의 예전 표시가 살아나도 현재 Redis 실행 번호와 다르면 사용할 수 없다. 최초 설치한 빈 Redis도 점검을 거쳐 DB0·DB1에 표시를 쓴다. 일반 재생 중의 피처 변경마다 이 표시를 다시 쓰는 것은 아니다. 초기 적재/새 실행 키 정리/재적재를 시작하면 DB0의 기존 표시는 먼저 지운다. 완료 영수증이 있다는 사실만으로 표시를 쓰지 않는다.

`redis_recovery_ready.py`는 외부에 고정한 기대값을 실제 Redis와 대조하고, 없는 키도 불일치로 센다. 같은 경계의 Delta 피처 이력에서 최신 리비전을 고르는 `latest_sessions`를 제공한다. 세션 전체 행동은 JSON의 필드 나열 순서가 아니라 **값과 목록 순서**를 비교하며 내부 압축 상태도 원래 값으로 풀어 비교한다. 검사 중 대상 값이 바뀌면 WATCH가 게시를 막는다.

입력 manifest는 신뢰된 복구/점검 작업이 **생산자와 writer를 멈춘 뒤** 만들어 Redis 밖에 보관한다. `writers_paused=true`는 운영자가 실제 정지를 마쳤다는 전제이며 이 도구가 생산자를 대신 멈추지는 않는다. 기대값을 현재 Redis에서 복사해 만들면 안 된다. `redis_server_run_id`에 이번 Redis 실행 번호를 고정하므로 오래된 외부 manifest도 새 실행을 자동 승인하지 못한다.

- DB0: 실제 검사한 `delta_versions`, 파티션별 **배타적** `behavior_boundary`, 체크포인트 위치, 배치 게시 기록, 해당 경계에서 계산한 `expected` 키/값을 기록한다. 처음부터 입력이 없는 설치는 실제 고정 Delta가 0행이고 모든 입력 경계가 0인 것을 확인한 뒤 `empty_snapshot_verified=true`, `feature_history_rows=0`을 기록한다. Redis에 피처가 남아 있으면 빈 스냅샷 검사를 통과하지 못한다.
- DB1: 설계서 4.3.1대로 재생 Delta 재적재 범위 밖이다. `replay_run_id`는 빈 문자열, `live_state_policy=retain_saved_state`, `live_snapshot_checked=true`로 저장 파일에 남은 상태의 일관성을 확인한다. 잃은 행동을 재생 이력으로 되살리지 않는다. 빈 경우도 확인 뒤 표시를 쓰고 새 행동부터 다시 쌓는다.
- 내부 운영용 `run_id`와 체크포인트·경계·Delta 버전·manifest 해시는 외부 증빙용이다. 이 값들을 완료 표시의 추가 필드로 쓰지 않는다.

```text
python /opt/data06/redis_recovery_ready.py --manifest /state/recovery/db0.json --manifest /state/recovery/db1.json --report /state/recovery/check-result.json
```

`--watch`는 같은 연결 객체로 Redis 실행 번호를 관찰한다. 새로 뜨면 외부 manifest를 다시 읽고 점검한다. 손실 때문에 맞지 않으면 표시하지 않고 대기한다. 경계를 다시 고정하고 재적재를 마친 운영자가 새 실행 번호의 manifest를 임시 파일→rename으로 갱신하면 재검사한다. 이전 manifest의 실행 번호만 바꾸는 것은 실제 경계·입력 검사를 대신하지 않는다. Compose의 `recovery` 프로필에 Python 전용 `redis-readiness`를 준비했다. Spark를 시작하는 서비스가 아니며 팀 배포 설정에는 인프라 담당이 같은 절차로 연결한다.

같은 Redis 실행 안에서 새 재생을 시작하거나 이미 통과한 경계를 다른 경계로 바꿀 때는, 초기 적재/경계 고정 뒤 **once 명령을 다시 실행하거나 점검 서비스를 재시작**한다. watch는 Redis 서버 실행별 기동 점검용이며 모든 manifest 수정이나 새 재생 실행을 자동 감지하는 스케줄러가 아니다. 이 점검을 마치기 전에는 생산자와 writer를 재개하지 않는다.

직접 Kafka 소비자는 **작업의 최초 호출부터 매번** 현재 실행 번호·재생 실행의 완료 표시를 확인한다. 표시가 없거나 오래되면 첫 배치도 쓰지 않는다. Redis 연결 오류가 나면 **이미 읽은 배치를 메모리에 둔 채**, 새 완료 표시가 확인될 때까지 기다린다. 완료 뒤 기존 Lua 위치 CAS로 같은 배치를 재적용하고, 처리 위치 기록이 성공한 뒤에만 Kafka offset을 커밋한다. 정상 연결 중에도 실행 번호 변경을 감지해 오래된 RDB에 바로 이어 쓰지 않는다. Kafka 소유권/보존 한도 오류나 데이터 오류는 숨기지 않는다. Redis 복구 대기 중 Kafka 재배정이 발생한 경우의 재시작은 기존 그룹 위치·복구 영수증 절차를 따른다.

운영 일 배치의 `online_features.daily_interest.publish`도 함수 자체에서 같은 점검을 먼저 기다린다. CLI·Airflow 재시도가 이 함수를 새 연결로 호출해도 동일하다. 이때 Spark의 일회용 행 iterator를 소비하거나 staging/user/pointer 키를 쓰기 전에 기다린다. 게시 도중 Redis 연결이 끊기면 오류를 상위 작업에 반환한다. 이미 소비한 iterator를 함수 안에서 재사용하지 않고, 상위 작업의 재시도가 같은 고정 Delta 입력에서 새 iterator를 만들어야 한다.

표시를 만들기 위한 초기 적재·복구는 일반 게시와 다르다. `publish_for_recovery`는 **모든 writer 정지 선언(`writers_stopped=True`)·DB0·기존 표시 제거**를 확인한 경우에만 표시 없이 원래 게시를 수행한다. 운영 호출처는 bootstrap_redis와 recover_redis뿐이며 일반 일 배치 CLI는 이 함수를 사용하지 않는다. 이 함수가 표시를 쓰지는 않고, 재적재 뒤 별도 일치 점검이 성공해야 표시를 쓴다. 표시를 먼저 임의로 써서 초기 적재의 대기를 우회하면 안 된다.

검증 범위: `verify_redis_restart.py`는 전용 Redis에서 실제 SIGKILL, 마지막 저장 뒤 쓰기 손실, RDB 없는 재기동을 시험한다. 팀 공용 Redis를 멈추지 않는다. 같은 프로세스의 실제 writer/일 배치 함수와 재접속 guard를 검증하지만 웹/API 호출·실제 Kafka poll 루프·VM 전원 중단·하루 성능 시험은 별도다.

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
