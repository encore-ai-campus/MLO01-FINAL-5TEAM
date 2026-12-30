# 7주 데이터 04 · 재학습 입력 게시

## 실행 순서

재학습용 ml-train 이미지(mlops/deploy/airflow/Dockerfile 기반)에서 실행한다. 저장소 루트와 data-pipeline을 PYTHONPATH에 포함한다. REPLAY_RUN_ID는 원천과 같은 재생 ID로 지정한다. REPLAY_REDIS_CLOCK_URL과 S3 읽기 인증은 실행 환경에서 주입한다. S3 호환 저장소에서는 AWS_ENDPOINT_URL_S3도 지정한다.

```sh
set -eu
root="${ML_RETRAINING_OUTPUT_ROOT:-/opt/airflow/shared/retraining}"
python -m data06.prepare_retraining --source "$root/input" --work "$root/prepared" \
    --destination "$root/exports" --replay "${REPLAY_RUN_ID:?}"
```

2019-12-01 00시 UTC 경계의 일 배치 완료와 재개 확인 기록을 검사한다. 처리 도중 원천이 바뀌거나 기존 게시물과 다르면 중단한다. 같은 입력은 재시도할 수 있다. prepared/<run>/sources.json에 마감별 감사와 입력 해시를 기록하고 exports/<run>/data.json과 33개 자료를 검증한다. 완료 표시 data.json.sha256은 맨 마지막에 게시한다. 내보내기 경로는 하드링크를 지원해야 한다. 이미 고정된 목록을 옮기는 data06.export_retraining 단독 실행에는 경계 검사가 없으므로 자동화에는 위 명령을 사용한다.

## 원천 계약

input/<run>/에 다음 자료를 먼저 고정한다. 시각은 UTC다. 다른 실행의 자료에 ID만 바꿔 넣지 않는다.

- sample/manifest.json과 200 basis points 사용자 파일, 시간·원본 파일·행 순으로 정렬한 events.parquet. 행동 열은 replay_run_id, source(replay), event_id, event_time_utc, source_file, source_row, session_id, raw_session_id, user_id, product_id, event_type, price다.
- requests.jsonl은 replay_run_id, request_id, event_id, user_id, session_id, visible_event_count, read_at_utc, browser_purchase_ids, retriever_version, excluded_ids를 담는다. sessions.parquet은 source, replay_run_id, session_id, user_id, last_event_at_utc, confirmed_at_utc, label_status, has_late를 제공한다. 확정되지 않았거나 늦은 기록이 있는 세션은 제외한다.
- 대신 ML 재구성 자료 reviewed.jsonl을 쓸 수 있다. 요청의 excluded_ids 대신 eligible_purchase_ids, truth_final_at_utc, last_raw_session_event_utc가 필요하다. 두 요청 파일을 동시에 넣지 않는다. 실제 요청이나 구매 자료가 없으면 임의로 생성하지 않는다.
- interest_batches.json에 replay_run_id와 batches 배열을 넣는다. 각 항목에는 cutoff_utc와 available_at_utc를 기록한다.
- 00/purchase, 06/purchase, 12/purchase, evaluation 각각에 snapshot/{snapshot.json,observations.jsonl,truth.jsonl,visits.jsonl}, team_labels.parquet, confirmations.jsonl을 둔다. 각 purchase 폴더의 audit_uri.txt에는 해당 학습 감사 S3 URI를 넣는다. 월말 평가는 evaluation/quality-audit.json을 사용한다.

생성기는 원천 요청과 행동을 대조하고 11월 27일 00·06·12시 마감별로 학습·검증·평가 시각을 검사해 HH-requests.review.jsonl을 만든다. 구매 스냅샷·감사와 재생 로그 수집은 선행 작업이다.

## Airflow 연동 요청

replay_automation의 월말 close_day 성공 뒤 refresh_materials 앞에 전용 쓰기 작업을 연결한다. 분기 반환값과 의존성을 함께 갱신하고 기존 trigger_training 순서를 유지한다. 입력은 읽기 전용으로 두고 전용 작업에만 prepared와 exports의 해당 실행 쓰기 권한을 준다. 기존 워커의 읽기 권한과 _ml 쓰기 범위를 유지한다. ML_REPLAY_CATALOG_ROOT는 exports/<run>의 절대 경로로, ML_REQUIRE_CUTOFF_MANIFESTS는 1로 지정한다. 첫 실행 때 원천 생성 완료, 동일 볼륨 가시성, 재시도 및 완료 표시 확인 후 다음 단계 진행을 검증한다. 이 PR은 DAG와 운영 권한을 변경하지 않는다.

## 검증

저장소 루트에서 python data-pipeline/tests/retraining/verify_retraining_export.py 및 python -m unittest discover -s data-pipeline/tests/retraining를 실행한다. FORMAT_ONLY_329는 모의 감사·정답을 사용하는 형식 시험 전용이다. 실자료 학습 결과로 사용하지 않는다.
