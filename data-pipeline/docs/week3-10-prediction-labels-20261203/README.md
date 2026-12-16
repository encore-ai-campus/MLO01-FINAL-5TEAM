# 3주-데이터-10: 팀 Delta 계약·예측별 정답

> PR 리뷰 후 추가 검증: [리뷰 반영 결과](review-verification.md). 관련21개 통과, Delta import 차단 전체80개(67통과·13skip·오류0), Spark/Delta 경계15개 재확인. 아래20개는 최초 게시 당시 기록이다.


작업자: 이재원. Plane #201의 2026-12-03 PM 추가 요청 3건 대응.
변경 범위는 data-pipeline이다. 웹·ML·mlops·인프라 소스, 관계표와 학습표는 변경하지 않는다.

## 입력과 출력

| 항목 | 읽는 값·규칙 |
|---|---|
| 예측 시각 | Delta `replay_time_utc` |
| 모델 버전 | Delta `conversion_model_version` |
| 예측 확률 | Delta `purchase_probability` |
| 정답 행 식별자 | `(replay_run_id, prediction_id)`; `request_id`는 NULL 허용, 조인에 사용하지 않음 |
| 세션 결과 연결 | `(replay_run_id, session_id)`로 그룹화하고 사용자 ID 대조 |
| 새 시험 예측 | `schema_version="2"`, `log_id=prediction_id`, `request_id=null` |
| 결과의 기존 열 | `predicted_at`, `model_version`, `prediction_probability` 이름 유지. 위 입력 세 열을 매핑 |
| 시간대 | Spark SQL UTC, datetime도 UTC로 해석 |

`reco.prediction_labels.normalize_prediction`은 팀 Delta 이름을 우선한다. 옛 로컬 입력은 새 열이 아예 없을 때만 별칭으로 받는다. 새 열의 NULL을 옛 열 값으로 채우지 않는다.

`data06/prediction_outcomes.py`는 버전을 고정한 예측 Delta와 세션·구매 Parquet, 처리 완료 JSON을 읽는다. SQLite를 열지 않으며 분산 세션 그룹에서 공통 `classify`를 호출한다. 기존 SQLite 기반 로컬 평가 함수는 호환을 위해 남아 있지만 이 Delta 작업에서는 사용하지 않는다.

## 정답 규칙

- 예측 이후 같은 방문에서 구매하면 1. 예측 시각과 같은 구매는 제외.
- 늦은 기록이 있는 세션, web·loadtest는 제외. 사용자와 방문 시점이 맞지 않아도 제외.
- 열린 방문이나 다른 실행·없는 세션은 미확정.
- 미구매 0은 처리 완료 경계가 방문 종료 확정 시각을 **엄격하게 지난 뒤**에만 부여.
- 동일 예측 재전송은 하나로 합치고, 같은 키의 내용이 다르면 중단한다. 같은 스냅샷을 재실행해도 결과 행을 늘리지 않는다.
- 완료 경계가 뒤로 돌아가거나 확정값을 미확정으로 바꾸는 결과는 거부한다.

## 검증 자료의 구분

1. 이번 새 계약 시험: 기존 15개 경계 사례의 의미를 유지하고 입력만 최신 Delta 스키마 전체로 다시 저장. 16물리 행(동일 재전송 1건 포함) → 15개 정답. 재실행 후에도 15행·내용 동일인지 검사한다. `log_id=prediction_id`, `request_id=null`, 모델 버전·확률 보존도 검사한다.
2. 이전 VM 팀 시험 예측 4건: 당시 저장한 Delta 버전 1을 그대로 다시 읽는다. 이 시험 생산자의 `schema_version` 값은 2였지만 **ID·request 규칙은 예전 시험 형식**이었다. 원본을 수정하거나 새 형식 준수 자료라고 부르지 않는다. 기존 결과와 정답·상태 차이가 없는지 확인한다. 원본 log_id를 연결 키로 쓰지 않는다.
3. 단위 시험: DATA-10 전용 11개와 이미 병합된 DATA-02 회귀 9개를 분리해 총 20개. 이전 VM 당시의 11개 실행 로그도 역사 자료로 함께 제공한다.

모든 전달 정답 시험 출력은 `fixture_only=true`이다. 모델 성능 집계에 넣지 않는다. ML 담당의 실제 소비자 읽기 판정은 카드에 명시된 3주-ML-09 범위다.

## 전달 ZIP과 재실행

ZIP에는 현재 코드·검증 JSON·로그·신규 예측 Delta와 정답 Delta/Parquet·이전 VM 경계/세션/구매 자료·팀 시험 예측 Delta 원본·SHA-256 목록을 넣는다. 대용량 시험 데이터는 Git에 넣지 않는다.

프로젝트 루트에서 `PYTHONPATH`에 `data-pipeline`과 `data-pipeline/data06`을 추가한다. Spark 4.2.0, Java 21, Python 3.12, Delta 4.4.1 환경에서 실행한다.

```bash
python -m unittest tests.test_prediction_labels tests.test_prediction_outcomes tests.test_done_02510 -v
# 위 단위 명령의 작업 디렉터리는 data-pipeline이다.

spark-submit --master local[2] --driver-memory 2g \
  --packages io.delta:delta-spark_4.2_2.13:4.4.1 \
  data-pipeline/experiments/verify_prediction_outcomes_contract.py \
  --previous <ZIP해제경로>/evidence/previous-vm \
  --team-feedback <ZIP해제경로>/evidence/team-feedback \
  --output <새로운_출력_폴더>
```

위 검증기는 입력을 읽기 전용으로 사용한다. 출력 폴더는 새 경로를 주며, 그 안에서 같은 정답 작업을 두 번 호출한다. 완료 후 `verification.json`의 `complete`, `verified_cases`, `rows_after_reexecution`, `team_stored_predictions`와 `case-results.json`을 확인한다. 배포된 공용 테이블이나 Redis는 변경하지 않는다.

조회 예:

```python
spark.read.format('delta').load('<출력>/prediction_outcomes_test').select(
    'replay_run_id', 'prediction_id', 'request_id', 'label', 'status', 'reason', 'fixture_only'
).show(truncate=False)
```

이번 최신 출력은 로컬의 격리된 Spark/Delta 검증이다. 기존 VM 경로 `/state/done02510/vmdone-c08cc9f157/prediction_outcomes_test`는 이전 실행 자료이며 이번에 덮어쓰지 않았다.
