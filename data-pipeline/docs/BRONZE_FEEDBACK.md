# 피드백 표 전환과 복원

## 경로 선택

공용 신규 적재는 `DATA06_FEEDBACK_TABLE_NAME=bronze_feedback`을 명시한다.
저장 위치는 `DATA06_FEEDBACK_DELTA_URI/<run-id>/bronze_feedback`이다.
이전 실행과 백업은 원래 경로를 유지한다. 설정을 생략한 이전 작업은 계속
`feedback_raw`를 사용한다. `logs`는 구형 메시지를 위한 호환 경로다.
한 실행의 토픽·표·저장 경로를 중간에 바꾸지 않는다. 조회와 탈퇴 처리에도
적재와 같은 환경 변수를 사용한다. 기존 삭제 승인 절차를 유지한다.

## 이관

1. 기존 Delta 버전과 그 커밋에 대응하는 Kafka 파티션별 다음 위치를 함께 고정한다.
   마지막 저장 행만으로 시작 위치를 추정하면 중복으로 제외된 행을 놓칠 수 있다.
2. Spark에서 `migrate_feedback.migrate_snapshot(spark, source, version, target, receipt)`를 호출한다.
   target은 새 실행의 bronze_feedback 경로, receipt는 쓰기 가능한 영속 파일 경로다.
   동일한 입력은 재검증한다. 원본 변경이나 대상에 추가 적재가 시작된 뒤에는 덮어쓰지 않는다.
3. 새 실행 ID와 새 체크포인트를 선택한다. 최초 실행에서만
   `DATA06_STARTING_OFFSETS_JSON`에 실제 토픽과 파티션별 다음 위치를 넣는다.
   예시 형식은 `{"example_topic":{"0":12,"1":34}}`이다. 실제 토픽의 모든 파티션이 필요하다.
   재시작 시 동일한 실행의 Spark 체크포인트를 유지한다.
4. Kafka 경계까지 (replay_run_id, log_id)의 고유 개수와 각 원본 파티션·오프셋을 대조한다.
   기존 읽기 작업과 복구 의존성을 확인한 뒤 기존 적재 중단을 별도 결정한다.

## 백업

`scripts/feedback_backup`은 백업 전용 Spark 작업과 로컬 복원 도구다.
기존 실행기가 export_runtime.py를 /backup-code/export.py로, backup_restore.py와
plan.json을 같은 디렉터리에 주입한다. 인증과 접속 설정은 실행 환경에서 관리한다.
로컬 단일 Spark 실행기를 사용한다. Python 최적화 모드는 금지한다.

계획에는 run, remote_output(비어 있는 새 경로), delta(name과 uri 목록),
max_delta_rows, max_feedback_rows, mlflow_files(path와 file_size 목록),
max_artifact_bytes가 필요하다. 기존 feedback_raw, 별도 이관본 bronze_feedback,
신규 서비스 bronze_feedback_service를 구분한다. 신규 서비스의 실제 표 이름은
bronze_feedback이다. 필수 자원은 optional로 지정하지 않는다.

내보내기 결과의 passed와 필수 표 목록을 확인하고 아카이브 SHA-256을 대조한다.
행을 다시 쓴 표의 백업 버전은 0이며 origin_version에 원본 버전을 남긴다.
로컬 계획 resources는 name, kind(delta), path, version과 origin에 원본 URI·버전을 둔다.
아티팩트는 kind를 artifacts로 지정하고 immutable을 true로 설정한다.

```sh
python backup_restore.py preflight --plan plan-local.json --output snapshots
python backup_restore.py backup --plan plan-local.json --output snapshots
python backup_restore.py restore --backup snapshots/ID --output restored
```

12월 16일 검증에서는 Kafka 4,203,609건에서 추가 사본 646건을 제외한
4,202,963행이 원본 v40과 복원본에서 일치했다. 누락과 중복 저장은 0건이었다.
기존 표 v2937의 2,236,269행과 별도 이관본 702행에서 빠진 키도 없었다.
Airflow 수동 호출로 Delta 9개 표와 MLflow 파일 58개를 검증했다.
자정 예약 실행 및 이전 적재 종료는 이 검증 범위에 포함하지 않는다.

## 재생 예측 검증과 운영 교체

형식 1·2의 재생 구매예측에서만 원본 세션 ID의 NULL을 허용한다.
이때 replay_run_id(예약 값 no_replay 제외), event_id, session_id가 모두
유효해야 한다. 빈 문자열과 공백 문자열은 원본 세션 ID로 인정하지 않는다.
화면·부하 시험·노출·클릭에는 이 예외를 적용하지 않는다.

1. 실행별 토픽·시작 위치·Delta 경로·체크포인트·Spark 쿼리 ID를 기록한다.
   구매예측 요청 소비자의 파드와 파티션별 대기도 별도 기록한다.
2. 두 적재 서비스는 한 번에 하나만 교체한다. 기존 이미지에 단일 파일을
   마운트할 경우 공용 ConfigMap은 유지하고 서비스별로 검증된 feedback.py를
   사용한다. 동일한 체크포인트에 작성자 두 개를 동시에 실행하지 않는다.
3. 이전 쿼리 ID 복원과 RUNNING 상태를 확인한다. 입력이 있으면 다음 커밋의
   파티션별 위치와 Delta 버전·삽입 건수를 대조한다. 입력 대기 중이면
   Kafka 끝 위치와 마지막 커밋 위치를 대조하고, 같은 이미지·코드의 임시
   Delta에서 적재와 재처리를 별도로 확인한다.
4. 다음 이미지 전환 시 feedback_storage.py와 feedback.py를 같은 리비전으로
   배포한다. 명시적으로 선택한 표 이름과 최초 시작 위치의 설정을 유지하고
   임시 파일 마운트가 새 이미지의 코드를 가리고 있지 않은지 확인한다.
   복구 시에도 기존 체크포인트나 Delta 표를 초기화하지 않는다.

## 재학습 입력 조회

기존 인계본은 원래 표와 버전으로 보존한다. 새 실행은 새 출력 폴더에서 시작한다.
피드백 적재 실행 ID는 경로에, 행동 재생 실행 ID는 run_id에 넣는다.
각 마감의 처리 완료를 확인한 후 실제 표 URI와 Delta 버전을 고정한다.
이전 표의 버전 번호는 재사용하지 않는다.

```python
from data06.bronze_input import TABLE, source, training_inputs

# base는 run_id, start, cutoff 및 bronze_feedback 항목을 담은 추출 계획이다.
# start와 cutoff는 UTC ISO 8601 문자열이다.
base[TABLE] = {"uri": feedback_table_uri, "version": verified_version}
plan = {"base": base, "tables": {**other_pinned_tables, TABLE: source(base)}}
requests, predictions = training_inputs(spark, plan)
```

계획을 저장한 뒤 재시도 시에는 같은 계획을 읽고 validate(plan, base)로 대조한다.
예측 ID 충돌 검사와 정답 확정은 기존 후속 단계에서 수행한다.
이 함수는 입력 DataFrame만 반환하며 학습 요청, 감사 게시, 적재 작업 전환을 실행하지 않는다.
