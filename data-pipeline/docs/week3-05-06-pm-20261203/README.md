# 3주 데이터 05·06: 12/03 PM 답글 반영 및 VM 검증

작업자 이재원. 기준 dev `912c2b2fc29631a950e9fb5b53648347331ff986`, 이슈 #157, 브랜치 `feat;#157` → `dev`.
웹·ML 코드는 수정하지 않았다. 아래 데이터는 계약 검증용 입력이며 실제 사용자 행동·모델 평가 자료가 아니다.

## 05 #171: 피드백 형식과 연결

실행 ID `vm171-6bbc0a2fb9`. 팀 Kafka 3브로커 → Spark 4.2.0 → 공유 NFS Delta에서 시험했다.
토픽 3파티션, 복제 3, min.insync.replicas=2, LogAppendTime, 생산자 acks=all. 드라이버·실행기 힙 각각 768m, 실행기 1코어. 공용 Redis는 변경하지 않았다.

| PM 요청·시험 | 결과 |
| --- | --- |
| 예측 log_id=prediction_id, request_id=NULL | 예측 4행 일치. 두 가지 잘못된 형식은 거부 |
| 클릭 → 노출 → 예측 연결 | 클릭.impression_id → 노출.log_id → 노출.prediction_id → 예측.prediction_id, 4/4건 연결 |
| 노출의 feature_read_at, interest_day_revisions, interest7d_as_of_at | 노출 4행 모두 Delta 열에 저장, 중첩 리비전 원문과 일치 |
| 로그인 사용자 시험 | user_id가 있는 web 로그 3행 포함 |
| 재전송·저장 직후 실패·같은 체크포인트 재시작 | 물리 전송 36건, 고유 로그·최종 Delta 12행, 누락 0·중복 0·필수값 누락 0 |
| 출처·실행 구분 | replay 6 / web 3 / loadtest 3행, web의 replay_run_id=NULL 유지 |
| 기존 열이 없는 Delta 표 전환 | 기존 스키마 표에 신규 3열 추가 후 12행 적재·노출 4행 값 보존 |

`interest_day_revisions`는 중첩 맵을 보존하도록 VARIANT로 저장한다. 기존 행의 신규 열은 NULL이며, 신규 스키마 전환은 단일 적재 작업이 수행한다.

예상한 강제 실패는 `fail-after-delta`의 exit 1이며, 로그에서 `INJECTED_FEEDBACK_FAILURE_AFTER_DELTA`를 검사했다. 최초 시도는 토픽 생성 직후 메타데이터 전파 전 조회로 실패했다. 시험 생산자에 최대 30초의 leader/ISR 준비 확인을 넣어 새 실행에서 통과했으며, 복제·확인 조건을 낮추지 않았다.

지연은 정상 부하 성능으로 해석하지 않는다. 최초 콜백까지 p95 15.415초/Delta 저장까지 34.153초, 재전송 시 15.826초/32.755초, 실패 복구 시 78.339초/96.863초다. 앱 매번 기동·강제 실패·검사·재시작 대기가 포함된 소규모 availableNow 시험이다. AWS/VPN 지연을 재지 않았다.

증빙: [05 최종 검증](05/verification-final.json), [05 단계별 실행](05/progress.json), [코드 바이트 대조](05/source-pr-comparison.json). 원본 로그·Delta·체크포인트는 별도 첨부 ZIP에 포함한다.

## 06 #172: 초기 적재·복구 중 유입·예측 발행 직전 장애

실행 ID `vm172-902ea32d51`. 팀 Kafka/Spark/공유 NFS Delta 및 **전용 시험 Redis**에서 수행했다. 공용 Redis를 비우거나 기존 실행을 중지하지 않았다.

| PM 요청·시험 | 결과 |
| --- | --- |
| 이전 실행 표시가 남은 Redis → 초기 적재 → 실제 재생 시계 시작 | 초기 키 보존·11/01 첫 요청 관심/구매/열린 세션 조회 통과 |
| Redis 지우고 같은 경계까지 복구 2회 | 57키×2회 모두 동일, 복구 12.059초 / 11.945초 |
| H/E 동결 뒤 실제 화면 형식 메시지를 Kafka에 발행 | 행동·정제 파티션 1의 offset 4에 유입. 동결 경계 복구에서 제외하고 재개 시 정확히 1회 반영 |
| 예측 요청 Kafka 발행 직전 강제 종료 | exit 92, `2019-Nov.csv.gz:10` 요청 0건인 지점에서 종료·처리 위치 미전진 |
| Delta 복구·같은 경계 반복 복구·재개 | 빠진 요청 복구, 고유 예측 요청 5건·복구 입력 동일. 최종 상태 반복 복구 일치 |
| 최종 원본/정제/Redis | 원본 12·정제 12·통과 8. Redis 누락/중복 반영 0, Delta 누락/원본 위치 중복 0 |
| 직전 관심 세대·오래된 배치 키·공용 읽기 | 복원/정리 및 처리 위치 도달·미도달·pending·구매 여부 확인 통과 |

원래 경계는 행동/정제 각각 `{0:5,1:4}`(exclusive)다. Kafka에 들어온 새 화면 메시지를 파일 큐에만 보관한 시험으로 대신하지 않았다.

예측 Kafka **물리 메시지는 14건**이다. 반복 복구로 같은 prediction_id의 사본이 생기는 at-least-once 경로이며 **물리 중복 0을 뜻하지 않는다**. 고유 요청은 5건으로 유지됐고 누락된 요청이 복구됐다. 실제 예측 소비자의 중복 제거·실제 화면 API·쿠폰 조회는 이번 시험에 포함되지 않았다. PM이 지정한 대로 **PR #150 병합 뒤 화면/쿠폰 연결 확인은 남아 있다**(12/03 조회 시 PR150 미병합).

증빙: [06 최종 검증](06/verification.json), [발행 직전 장애](06/prediction-failure-recovery.json), [복구 중 Kafka 경계](06/inflight-kafka-boundaries.json), [첫 요청](06/first-request.json), [코드 바이트 대조](06/source-pr-comparison.json).

## 코드 범위와 재현

검증 VM에만 있던 15개 data06 파일을 dev에 반영하고 checkpoint_paths.py·host_metrics.py 및 관련 시험을 함께 포함했다. 기존 기본값을 유지하며 체크포인트 환경변수, Delta 별도 배치 상한, 측정 보조 코드도 포함된다. 새로운 성능 달성 결과로 주장하지 않는다. SQLite로 판정을 되돌리지 않았다. 판정은 Spark, Redis는 직접 Kafka 소비 방식이다.

런타임의 `feedback.py`, `delta_contract.py`, `recent_actions.py`, `refined.py`, `recover_redis.py`, `bootstrap_redis.py`, `spark_decision.py`, `checkpoint_paths.py`, `verify_data06_recovery_contract.py` 9개와 PR 소스의 SHA-256이 두 실행 모두 바이트 단위로 같다. `source-pr-comparison.json` 참조. Git 체크아웃 시 줄바꿈 정책이 적용될 수 있다.

`experiments/run_feedback_vm_pm0506.py`, `run_recovery_vm_pm0506.py`는 이번 **VM 전용 실행 기록**이다. 기존 테스트 이미지/공유 NFS/전용 시험 경로를 사용하는 관리자가 실행하며 공용 Redis 주소를 복구 시험 대상으로 바꾸지 않는다. 새 UUID 실행·새 토픽·새 체크포인트를 사용한다.

배포 시 data06/*.py를 code/에, libs/를 code/libs/에, reco의 __init__.py·replay_status.py·replay_parquet.py를 code/reco/에 놓고 Python zip으로 배포했다. 피드백 보조 파일 매핑은 아래와 같다.

| 저장소 파일 | VM code/의 이름 |
| --- | --- |
| experiments/feedback_vm_fixture.py | feedback_fixture.py |
| experiments/feedback_vm_entry.py | feedback_entry.py |
| experiments/feedback_vm_inspect.py | feedback_inspect.py |
| experiments/pm0506_unit.py | pm0506_unit.py |

단위 시험은 `tests.test_checkpoint_paths`, `tests.test_recovery_seed_contract`, `tests.test_recovery_storage_contract` 총 **20/20** 통과했다. 피드백 runner는 publish → 저장 직후 강제 실패 → 읽기 확인 → 같은 체크포인트 재시작 → 재전송 → 읽기/연결/스키마 검사 순서다. 복구 runner는 전용 Redis를 띄워 `verify_data06_recovery_contract.py`를 실행하고 시험 컨테이너를 정리한다. 두 실행의 전체 입력·명령·로그·스냅샷은 첨부 ZIP에 남겼다.

## O/X

| 항목 | 상태 |
| --- | --- |
| 05 PM 추가 계약 2건·로그 연결·신규 필드 VM 검증 | O |
| 06 초기 적재·실제 Kafka 유입·발행 직전 장애·반복 복구 VM 검증 | O |
| 05 AWS Kafka/VPN 실제 지연 | 미측정(이번 시험은 노트북 Kafka) |
| 06 실제 화면 반영·쿠폰 조회 | X: PM 지정 PR150 병합 후 |
| 공유폴더 업로드·Plane 댓글/카드 상태 변경 | 미수행: 전달용 ZIP·댓글 초안 제공 |
