# 일 배치 오류 요약 정렬·동일 시도 재게시 검증 (2026-12-02)

## 범위
188번 감사 시험 게시기·DAG 요청 코드는 원래 상태로 돌렸고 이번 커밋에서 변경하지 않았다. 조성현님이 188번의 시험 입력과 전체 Airflow 재실행을 담당한다. 이번 변경은 daily_quality_batch.summarize_checks에서 오류 요약을 만들기 전 검사 ID와 결과로 정렬하는 것이다.

## 실제 배치 실행
verify_daily_republish.py는 실제 daily_quality_batch.main을 호출한다. 원본은 공용 해시 사용자 2% 11월 Parquet다. 11/17 UTC 하루119,424행을 별도 Delta silver_behavior 버전0으로 고정하고 기존 일 배치 검사(Soda10+분포6)를 수행했다. 정상16검사가 통과해 게시되었고 warm 실행 검사·저장 시간16.182초다. 기준값은 기존 로컬 검증용 설정이며 팀 공식 기준 판정을 대신하지 않는다.

## 실패와 재게시
실제 원본에서 추린128행과 필수 검사를 복수 누락시킨 계약으로 일 배치를 실행했다. 누락된 검사10개와 실행 오류1개가 기록되고 후속 진행은 차단됐다. Delta 감사 커밋 후 실제 S3 호출 직전에 TimeoutError를 주입해 게시에 실패시켰다. 같은 run_id/snapshot_id/attempt=1로 실제 배치를 재실행하며 스캔 결과 순서를 역순으로 전달했다. 오류 요약 문자열은 동일했고 게시용 Delta 감사 행은1건이었다. 검사별 결과 표는 별도 표로 체크별 행을 유지한다.

## 실제 게시 JSON
- daily-real-example-audit.json: S3Mock에서 내려받은 정상 게시 원문(수작업 예시 아님)
- missing-retry-audit.json: 동일 시도 재게시 후 내려받은 실패 감사 원문
- verification.json: S3 객체 키·SHA256·입력 규모·재게시 검증 결과
- airflow-audit-fields.json: 정상 감사 원문에서 추출한 Airflow 대조용4필드. audit_attempt=감사 JSON의 attempt.

이번 배치에서 실제 검사한 표는 silver_behavior 하나이며 delta_versions도 {"silver_behavior":0}만 담았다. gold_session_feature를 검사했다고 게시하지 않는다. 이 버전은 이번 로컬에서 만든 고정 Delta의 실제 버전이며 팀 저장소 버전으로 간주하면 안 된다.

## 재현
mlo-data09-local:latest(Spark4.2/Delta4.4.1/Soda)에서 실제 검증 스크립트를 실행한다. /team=저장소, /samples=공용2%표본, /results=새 빈 결과 디렉터리, /sdk=boto3 런타임, /ivy=캐시. S3는 독립 adobe/s3mock:4.9.0이며 AWS_ENDPOINT_URL_S3=http://data0304-s3:9090, MODEL_BUCKET=daily-republish-local이다. 테스트용 자격증명만 쓰며 실제 AWS 자격증명을 사용하지 않는다. `python /team/data-pipeline/data09/verify_daily_republish.py`를 실행한다.

## 완료와 남은 일
로컬 데이터 배치 요청2건은 완료했다. 정렬 단위2개 통과. Airflow qa-good/qa-good-again 교체 단계 재실행은 데이터 담당 범위에서 제외했고 조성현님 결과를 기다린다.
