# 기존 학습과 신규 평가를 분리하는 월말 수집

기존 11월 전체 실행에는 TRAINING_SOURCE를 설정하지 않는다. 신규 평가 실행은 2019-11-26T23:50:00Z에 시작한다. 12월 1일 00시 UTC 일 마감과 재개 확인 후 기존 prepare_retraining --auto-plan 경로를 사용한다.

## 실행 전 합의

- TRAINING_SOURCE는 이름이 nov-full-20261212인 읽기 전용 폴더다. sample/manifest.json과 공식 2% 사용자 파일, 원본 실행 ID와 출처가 검증된 events.parquet, ML 검수 원본 reviewed.jsonl, 실행별 interest_batches.json 및 00·06·12/purchase 스냅샷·정답·확정 기록을 준비한다.
- 신규 실행 폴더는 기존과 같은 completion.json, sample, responses.jsonl, interest_batches.json을 제공한다. 신규 실행의 월말 감사와 정제 행동·피드백 Delta 버전은 신규 실행의 처리 경계와 일치해야 한다.
- TRAIN_RUN_TEMPLATE 기본값은 {run}-{hour}이다. hour는 2019112700, 2019112706, 2019112712이고 각 TRAIN_AUDIT_ATTEMPT_00·06·12 기본값은 1이다. data06.split_retraining.audit_requests(env, run)으로 발행 전에 조합을 확인한다. 인수 run은 신규 평가 실행 ID다.
- 기존 스냅샷별 실제 품질 검사 결과를 공용 publish_audit로 새 학습 실행 ID에 게시하고 load_audit로 재확인한다. 기존 감사 JSON에 ID만 덮어쓰지 않는다. 정식 감사를 찾지 못하면 계획이 생성되지 않는다. 로컬 사전검사용 스냅샷은 정식 입력 확인 전 사용하지 않는다.
- Airflow 어댑터의 시작 시각 검사도 분리 모드에서만 11/26 23:50을 허용해야 한다. 요약을 요구하는 경로는 생성기 종료 및 summary.json 보존을 확인한다.

## 파일 계약

data.json 최상위 replay_run_id는 신규, training_replay_run_id는 지난 실행이다. cutoffs의 run_id는 각 학습 실행이다. interest_batches와 evaluation_interest_batches에 각각의 공개 이력을 기록한다.

HH/purchase 및 HH/recommendation/HH-events.parquet, HH-requests.review.jsonl은 지난 실행에서 가져온다. 각 마감 이후 행동은 제외한다. evaluation/ 및 HH/recommendation/HH-evaluation-events.parquet, HH-evaluation-requests.review.jsonl은 신규 실행이다. 요청과 정답 확정 시각이 같은 구간 안에 있어야 하고 종료 정각은 제외한다. visible_event_count는 해당 이력의 1부터 시작하는 위치다. verified_hashes에는 두 경로의 파일을 함께 기록한다.

평가 기간은 공용 ML windows 함수를 따른다. 운영 전 각 마감 6시간 후부터 추천 18시간·구매 72시간이 적용되는지 확인한다. 최소 100건 기준은 ML에서 별도로 검사한다. 모의 자료는 경로와 필드 대조용이다.
