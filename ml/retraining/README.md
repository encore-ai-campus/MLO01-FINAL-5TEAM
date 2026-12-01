# 공용 재학습의 ML 작업

이 문서는 팀 Airflow 3.4.0 공통 DAG에 연결할 구매·추천 재학습 절차를 설명한다. 연결 함수는 `airflow_tasks.add_model_tasks(model, request, audit, targets, worker)`다. 3주 차에는 추천 흐름을 연결하고 구매 경로는 같은 형식으로 단독 시험한다. 팀 등록·전환 담당자의 구현은 `worker`로 주입한다.

## 입력과 실행

- 공통 DAG에 `max_active_runs=1`을 설정한다. 정기 실행은 재생 시각 기준 기본 168시간, 시연 6시간이다. 트리거 중복 제거와 두 모델에 걸친 실행 잠금은 188번 공통 템플릿에서 맡는다. 성능 저하 감시 신호는 별도 경로다.
- `request`에 `run_id, model, mode, current_version, sample_version, snapshot_id, delta_versions, cutoff_utc`를 담는다. 추천 실행에는 학습 소스의 전체 Git 커밋을 `code_version`으로 전달하거나 워커 이미지 빌드에서 기록한 `ML_TRAINING_GIT_COMMIT`을 제공한다. 두 값이 있으면 같아야 한다. 시작 단계에서 커밋을 고정하고 학습·비교에서도 확인한다. 누락, 짧은 해시 또는 불일치 시 중단한다. 직전 실행이 있으면 `previous_cutoff_utc`도 전달한다. 각 워커는 시작 시 고정한 입력 표 버전과 공용 2%를 읽는다.
- 데이터 담당의 `data-pipeline/data09/events_contract.yaml`에는 팀 dev `24ad16bf` 기준 필수 검사 10개가 정의돼 있다. 같은 폴더의 `quality_gate.py`가 실제 검사명 집합과 수행 건수, 통과·실패 합계를 계약과 대조한다. 수행 건수가 10이어도 필수 검사 하나가 빠지고 다른 검사가 중복되면 `missing_check`로 기록하고 하위 실행을 차단한다.
- ML 첫 태스크는 품질 감사 결과인 `audit`에서 `status=pass`, `downstream_allowed=true`, `evaluated_checks`가 1 이상, `passed_checks`가 수행 건수와 동일, `failed_checks=0`인지 검사한다. 감사 원본에는 `run_id`와 `snapshot_id`가 없다. 188번 공통 DAG에서 그 감사 행에 해당하는 실행 번호와 입력 스냅샷 번호를 연결해 전달해야 한다. ML 태스크는 두 번호가 학습 요청과 모두 일치해야 다음 단계로 넘어간다.
- 학습·조기종료·교체 판정 구간은 `2019-12-01 00:00 UTC`를 넘을 수 없다. 종료 시각은 제외하므로 12/01 정각 종료는 허용하지만 정각의 행동·정답은 포함하지 않는다. 12월 최종 평가 자료를 재학습이나 후보 선택에 넣으면 중단한다.
- `steps.load_targets()`는 WBS 목표·예산 시트의 구조화된 사본 `targets.json`을 읽는다. 승인한 새 JSON 경로도 받을 수 있다. T-RET-08의 최소 개선 폭과 보조 지표 악화 허용 폭을 확정하기 전에는 다른 지표가 통과해도 등록·교체를 보류한다.

| 단계 | 워커가 제공하는 값 또는 동작 |
|---|---|
| 입력 고정 | `training_input(context)`가 돌려준 `snapshot_id`와 표별 `delta_versions`가 요청과 일치해야 한다. 표 버전은 0 이상의 정수이며 `true`나 `1.0`은 거부한다. 표본 버전도 요청과 일치해야 하고 비율은 공용 2%다. 최신 학습 행동 시각과 구매의 최신 정답 확정 시각은 모두 마감 미만이어야 한다. |
| 모델 생성 | 추천은 `build_relations(context, selected)` 후 `train(context, selected, retriever)`로 LightGBM을 학습한다. 구매는 `retriever=None`으로 로지스틱 회귀를 학습한다. 결과는 변경 불가능한 후보 버전 ID다. |
| 비교 | `compare(context, candidate)` 결과는 실행 번호와 현재·후보 버전을 포함한다. 추천의 세 비교는 동일 요청·사용자·적격 정답의 순서로 만든 순위 파일에서 52번 평가기를 실행해 얻는다. 각 비교 묶음에 `steps.population_digest`가 계산한 `population_sha256`을 기록한다. 구매는 31번 평가기의 세션 가중 AP·브라이어와 사용자별 짝지은 신뢰구간, 후보 3일 평가 결과를 사용한다. |
| 평가 판정과 후보 등록 | 평가 결과가 `keep`(기존 모델 유지) 또는 `defer`(판정 보류)이면 후보를 등록하지 않고 현재 서비스 모델을 유지한다. `candidate`이면 후보를 등록한 뒤 서비스 검증 결과를 확인한다. |
| 등록 후 서비스 검증 | 검증을 통과하면 서비스 모델 교체를 시도한다. 검증 결과가 `True`가 아니면 최종 결과는 `defer`다. 이때 후보는 이미 등록돼 있고 현재 서비스 모델은 그대로다. |
| 교체·복원 | `switch(context, candidate)`는 예상한 현재 버전을 조건부로 교체하고 직전 버전을 반환한다. `serving_version_is_healthy`가 실패하면 `rollback(context, candidate, previous)`로 복원한다. 188번 게시기는 동일 실행의 재시도에 같은 결과를 돌려주고, 다른 실행이 이미 바꾼 버전을 덮어쓰지 않아야 한다. 실제 버전 전환과 복구는 팀 게시기 연결 후 검증한다. |

## 추천 학습과 비교

ML 워커에서 `RecommendationStages(run_directory, provider, layout="dev")`의 `train`과 `compare`를 위 두 콜백으로 사용한다. 두 태스크가 같은 실행 전용 저장 위치를 읽어야 한다. 팀 dev에서는 53번의 `ml.rec_model.ranking_training.fit_ranker`와 52번의 `ml.rec_model.evaluation.comparison`을 호출한다. 개발용 최종 소스 구조에서는 `layout="local"`을 쓴다. 팀 dev의 53번 코드가 사용하는 기존 `reco` 모듈은 ML 워커의 Python 경로에 `data-pipeline/`을 추가해 읽는다.

| 제공 함수 | ML 단계에서 필요한 값 |
|---|---|
| `sample_users(context)` | 고정한 공용 2% 사용자 ID 문자열 집합. 입력 준비 단계가 준 `sample_user_list_sha256`과 실제 명단을 대조한다. |
| `fit_queries(context, selected)` | 53번 형식의 학습·조기종료 요청 묶음과 둘을 나누는 UTC 시각. 아래 `team_input`과 `session_id`, 후보별 `sources`도 필수다. 각 요청은 당시 사용 가능했던 관계표 버전과 준비 시각, 실제 가격 0 결측 정책의 순서 있는 float32 입력 18개, 구매 정답과 이용 가능 시각을 담는다. 학습과 조기종료는 각각 자기 구간 종료 전에 확보한 정답만 쓴다. |
| `current_bundle(context)` | 현재 버전, 준비 시각, 관계표 버전, 규칙 또는 혼합 순위. 혼합 순위에는 현재 모델 파일과 SHA-256도 필요하다. |
| `evaluation_period(context)`, `evaluation_queries(context, old_relation, new_relation)` | 공급자가 판정 종료 시각을 정한다. 시연에서는 그 시각 직전 한 주기(T-RET-07, 현재 6시간)를 사용하며 구간의 시작은 학습 마감 이후 또는 정각이다. 이전·새 관계표의 요청 번호·사용자·구매 정답·시각을 대조하고 종료 전 정답이 확정된 요청을 평가한다. |

공급자는 각 학습·조기종료·평가 요청에 `team_input`을 제공한다. `rows`는 요청 당시 보이는 `(Event, session_id)` 목록이며 과거 관심·구매 이력을 포함한다. `config`는 고정 정책, `neighbors`는 해당 버전의 관계표 내용, `browser_purchases`는 당시 브라우저 구매 목록, `interest_batches`는 명시한 `InterestBatch(cutoff, available_at)` 목록이다. 홈 읽기라면 `feature_read_at`도 전달한다. 게시 시각을 임의로 UTC 자정으로 채우지 않는다. 현재 계약에서는 `request_id`로 기준 행동을 찾고 `as_of`는 행동 시각 또는 홈의 피처 읽기 시각이다.

ML 단계는 기존 `prepare_team_training_request`로 입력을 다시 만들며 내부에서 호출용 `request_team_candidates`를 사용한다. 공급받은 후보 ID·순서·출처·입력 18개·순위 보조값이 재구성과 다르면 학습·평가를 중단한다. 원본 이력·배치 게시 시각·정책의 해시와 `input_route=team`, 실행 Git 커밋을 후보 기록에 연결한다. 기존 소표본 시험도 같은 재구성 함수를 통과시킨다. 원본 배열만 전달하는 이전 공급자는 거부한다. 이 검사는 공급 자료와 실제 팀 읽기 응답의 일치를 증명하지 않으며, 그 대조는 182·188번 연결에서 필요하다.

학습·조기종료 구간에서 양성·음성 후보가 모두 있는 요청마다 공급자가 고정된 원본에서 구한 `last_raw_session_event_utc`를 전달한다. 이 시각은 요청 시각부터 구매 정답을 사용할 수 있게 된 시각 사이에 있어야 한다. `candidate/training.json`의 `input_timing`은 두 구간 각각의 마지막 요청 시각, 마지막 원본 행동 시각과 해당 요청 ID를 기록한다. `train_cutoff_time_utc`는 학습 구간에 쓰인 마지막 원본 행동 시각이다. 공급자가 요약한 `last_training_event_utc`와 다르거나 요청별 근거가 빠지면 후보를 만들지 않는다.

평가 요청은 구간 시작 정각부터 포함한다. 구간이 학습 마감 정각에 시작해도 같은 규칙을 쓴다. 요청과 정답 확정은 모두 평가 종료 전에 있어야 하고, 비교에 쓰는 기존 모델과 각 관계표는 요청 전에 준비돼 있어야 한다.

평가 요청이 네 순위 파일 모두에서 0건이면 사용자 수 0·지표 및 신뢰구간 미산출을 기록하고 `defer`로 끝낸다. 현재 모델은 유지하며 등록·교체를 호출하지 않는다. 요청·사용자·정답이 서로 다르거나 한쪽 결과만 누락되면 오류다.

세 비교는 이전·새 관계표에 같은 규칙을 적용한 결과, 새 관계표에서 규칙순과 LightGBM 결합 순위를 비교한 결과, 현재 서빙 조합과 새 조합을 비교한 결과다. 후보·순위 목록 네 벌과 사용자 단위 신뢰구간을 남긴다. 관계표 비교의 후보 파일은 결합 방식 비교의 기준 파일과, 결합 방식 비교의 후보 파일은 서빙 묶음 비교의 후보 파일과 SHA-256이 같아야 한다. 다른 결과를 섞은 보고서는 자료가 부족해도 등록 판정 전에 거부한다. 동일 입력으로 태스크를 재시도하면 요청 내용과 모델·평가 파일의 SHA-256을 확인한 뒤 기존 결과를 돌려준다. 재시도 중 입력이나 파일이 달라지면 중단한다.

실행 후 `candidate/ranker.txt`, 실제 마지막 학습 행동 시각·학습 Git 커밋·입력 및 모델 해시를 담은 `candidate/training.json`, `evaluation/report.json`이 생성된다. 팀 등록·서비스 배포는 이 단독 시험 이후에 검증한다. 팀의 Delta·세션별 읽기와 실제 관계표 공급은 170번 등 팀 구현에서 연결한다.

## 구매 단독 실행

팀 DAG는 구매 요청의 `evaluation_period_utc`로 평가 구간을 시작 전에 고정한다. 시작은 학습 마감 정각 이후(정각 포함), 종료는 시작보다 늦어야 한다. 보고서의 평가 구간과 내부 판정에 적힌 현재·후보 버전이 이 실행에서 비교하기로 한 구간·모델과 일치해야 후보 등록 단계로 넘어간다. 구매 최소 건수는 `T-RET-02.conversion_sessions_per_label`을 보고서 생성과 판정에 동일하게 전달한다. 확률 지표가 부동소수점 오차로 0·1 경계를 1e-12 이내 벗어나면 경계값으로 맞추고, 그보다 큰 범위 오류나 NaN·무한대는 유효한 지표로 인정하지 않는다.

단독 실행은 설정의 평가 구간과 현재·후보 모델 파일의 SHA-256으로 같은 검사를 한다. 요청에도 평가 구간을 지정했다면 설정과 일치해야 한다.

ML 워커에서 아래 명령을 실행한다. 소표본 시험에서 로지스틱 후보를 실제로 학습·저장하고 불러와 기존 로지스틱·저장 LightGBM·장바구니 기준과 같은 행에서 비교했다. `candidate/report.json`, `evaluation/report.json`, `decision.json`이 새 출력 폴더에 함께 생긴다.

```sh
python -m ml.retraining.conversion_trial --spec run.json --snapshot team-export --samples sample/manifest.json --output run-output
```

`run.json`에는 위의 `request`·`quality_audit`, 팀 내보내기 4개 파일의 `export_sha256`, `training`, `evaluation_period_utc`를 둔다. `training`에는 `training_period_utc`, `validation_period_utc`, `training_bps={"logistic":200}`, `validation_bps=200`을 넣는다. C는 팀 32번의 학습 설정값을 쓴다. `baseline_models`에는 `current.model`, 선택적인 `current.calibration`, `lightgbm.model`, `lightgbm.preprocessor`, `cart.rates`의 경로를 넣고 `baseline_sha256`의 같은 자리에 파일 해시를 넣는다. 학습과 설정 선택 구간은 고정 마감까지, 평가 구간은 마감 이후다. 실행 가능한 소표본 구성은 `tests/test_conversion_trial.py`에 있다.

176번 단독 시험은 고정된 스냅샷의 정답을 읽는다. 실제 팀 정답표와 재생 실행 번호를 대조하는 경로는 203번에서 연결한다.

## 검증과 실제 연결 범위

`tests/test_steps.py`가 마감·표본·세 가지 추천 판정·구매 판정을 검사한다. `tests/airflow_fixture.py`는 임시 Airflow 메타데이터 DB와 가상 워커를 사용한다. Linux에서 메타데이터 DB 초기화 후 `ML_TEST_RESULT`를 새 결과 경로로 지정하고 이 파일을 실행하면 각 DAG 상태와 태스크 상태, 최종 판정을 저장한다. 이 시험 파일은 팀 스케줄러에 등록할 대상에서 제외한다.

11월 30일에는 팀 dev의 품질 판정 코드에 가상의 검사 결과를 넣고 감사 행 저장을 모의해 두 모델의 첫 태스크까지 대조했다. 정상 2건은 통과했고 검사 누락·중복·규칙 위반·실행 오류 8건은 차단됐다. 188번에서는 실제 감사 행이 같은 실행·스냅샷에 연결되고 실패 시 하위 학습이 시작되지 않는지 팀 DAG로 확인한다. 팀 시연의 36분 목표도 실제 정답 대기, 배치 정지, 두 모델 등록과 최종 버전 확인까지 같은 실행 번호에서 측정해야 판정할 수 있다.

로컬 Linux Airflow 3.4.0에서 팀 dev의 LightGBM 4.7.0을 별도 Python 프로세스로 실행했다. 가상 입력 40개 요청으로 학습하고 12개 요청으로 조기종료를 확인했다. 학습 때와 저장 후 다시 읽었을 때 점수가 같았다. 이후 별도 사용자 4명의 구매 정답이 있는 요청 4개로 세 가지 비교를 실행했고, 최소 100건 조건에서 보류됐다. 실제 팀 등록·전환과 재생 정답 대기를 포함한 시간은 팀에서 확인한다.

재현은 빈 결과 경로에 `ML_TEST_RESULT`를 지정하고 `ML176_RANK_PYTHON`에 팀 dev ML 패키지를 설치한 별도 Python 실행 파일, `ML176_RANK_OUTPUT`에 새 실행 폴더를 지정해 `tests/airflow_fixture.py`를 실행한다. `ML176_ONLY_REAL_RANKER=1`을 지정하면 실제 추천 학습·비교 사례만 실행한다. 품질 감사·관계표 제공·외부 게시 신호는 가상 시험용이다.

### 팀 dev 제출 범위

176번의 제출 파일은 13개다.

| 디렉토리 | 파일 |
|---|---|
| `ml/retraining/` | `airflow_tasks.py`, `conversion_trial.py`, `recommendation_stages.py`, `steps.py`, `targets.json`, `README.md` |
| `ml/retraining/tests/` | `airflow_fixture.py`, `test_conversion_trial.py`, `test_steps.py`, `test_recommendation_stages.py` |
| `ml/conversion_model/evaluation/` | `candidate_decision.py`, `paired.py`, `session_order.py` |

구매 비교에서 현재 모델의 보정 파일을 읽을 때 쓰는 `ml/conversion_model/models/logistic/calibration.py`는 174번 PR #129로 팀 dev에 병합됐다. 구매는 32번 학습 코드와 31번 평가기, 추천은 53번 학습기와 52번 평가기를 재사용한다.

팀 저장소 루트에서 기존 ML 워커의 Python 경로에 `data-pipeline/`을 포함하고 다음 명령을 실행한다.

```sh
python -B -m unittest ml.retraining.tests.test_steps ml.retraining.tests.test_conversion_trial ml.retraining.tests.test_recommendation_stages
```

공용 자료를 사용한 두 모델의 학습·평가는 177번, 팀 DAG의 실제 스케줄·감사 행 연결은 188번, 구매 정답표 대조는 203번에서 확인한다.
