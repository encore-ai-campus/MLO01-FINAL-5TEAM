# 추천 결과 비교

후보 모델과 비교 기준이 같은 요청에서 낸 추천 결과를 채점하고 비교한다. 요청별 추천 목록과 구매 정답을 파일로 읽는다. 아래 기본 `comparison` 명령은 데이터 파이프라인 소스, DB 연결, 모델 학습 없이 실행한다. 220번 순위 생성은 이 문서의 「220번 같은 후보의 규칙순·모델 결합순 비교」에 적힌 기존 추천 실행환경과 고정 입력 자료를 사용한다.

## 입력과 실행

후보와 기준을 각각 JSONL 파일 한 개로 준비한다. 새 평가에서 두 파일은 동일한 평가 기간·사용자 표본·구매 정답을 사용한다. 요청마다 한 줄이며 두 파일의 순서도 같아야 한다.

~~~json
{"request_id":"event-1","user":"user-1","eligible_purchase_ids":[42],"candidate_ids":[17,42],"ranked_ids":[17,42]}
~~~

| 항목 | 값 |
| --- | --- |
| `request_id`, `user` | 비어 있지 않은 문자열 또는 정수. 요청 번호는 각 파일에서 고유하다. |
| `eligible_purchase_ids` | 확정된 적격 구매 상품. 후보 100개 밖에 있는 적격 상품도 포함한다. 관측이 끝났고 적격 구매가 없으면 빈 목록을 쓴다. |
| `candidate_ids`, `ranked_ids` | 후보 상품 최대 100개와 순서대로 기록한 최종 추천 상품 최대 10개. 각 목록의 상품 ID는 고유하다. |

관측 미완료 요청은 파일을 만들 때 제외한다. 기존에 채점한 결과를 가져올 때는 `--input-format scored`를 사용한다. 각 행에 `request_id`, `user`, 참·거짓인 `has_truth`, 그리고 비교할 지표의 점수(0~1)를 기록한다.

기존 ML 환경의 NumPy로 저장소 최상위에서 실행한다.

~~~text
python -B -m ml.rec_model.evaluation.comparison --candidate candidate.jsonl --baseline baseline.jsonl --metric ndcg --repeats 1000 --seed 42 --output comparison.json
python -B -m unittest discover -s ml/rec_model/evaluation/tests
~~~

요청 건수·번호·사용자·정답 유무가 다르거나 번호가 중복되면 실패한다. 추천 목록으로 직접 채점할 때는 구매 정답의 상품 집합까지 일치해야 한다. `--metric`으로 후보 회수율, Recall@10, 적중률@10, NDCG@10 중 하나를 비교한다. 적격 정답이 있는 요청의 점수 차이를 구하고, 사용자 단위로 다시 표집해 95% 신뢰구간을 계산한다. 정답이 있는 사용자가 2명 미만이면 차이와 구간을 `null`로 남긴다. 출력에는 표집 단위·반복 횟수·시드와 입력 파일 SHA-256이 들어간다.

## 전환 범위

기존 누적 평가가 저장한 `cumulative-request-metrics.jsonl`과 `rolling30-request-metrics.jsonl`도 바로 읽을 수 있다. 한 파일에 여러 순위 방식이 들어 있으므로 `scored` 형식과 비교할 순위 방식을 지정한다. 반복 횟수와 시드는 기존 `protocol.json` 값을 사용한다.

~~~text
python -B -m ml.rec_model.evaluation.comparison --candidate cumulative-request-metrics.jsonl --baseline rolling30-request-metrics.jsonl --input-format scored --candidate-ranking ranker --baseline-ranking ranker --metric ndcg --repeats 1000 --seed 42 --output comparison.json
~~~

새로 채점할 때는 ML 실행에서 만든 후보·추천 순서에 확정 구매 정답을 연결해 기본 형식의 JSONL을 준비한다. 팀 실행을 전환할 때는 동일 표본의 기존 보고서와 새 결과를 먼저 대조한다.

## 220번 같은 후보의 규칙순·모델 결합순 비교

177번의 팀 입력 경로로 학습한 추천 모델이 준비된 뒤 같은 요청·후보·입력 18개에서 두 순위 방식을 비교한다. 원본 입력과 정답을 새로 만들거나 공용 표본을 다시 뽑지 않는다. 실제 학습·등록·배포와 팀 API 검증은 이 명령의 범위가 아니다.

선행 자료는 완료된 177번 모델 묶음, 고정 요청 `requests.jsonl`과 `manifest.json`, 그 명세에 연결된 공식 이벤트 사본, 고정 상품 관계 테이블 JSON, 실제 배치 사용 가능 시각 JSON이다. 기존 51,756건 고정본은 공식 2% 안에서 별도로 정한 개발 평가 요청이며 새 사용자 명단이 아니다. 이 요청·정답의 체크섬과 표본 근거를 유지한다.

### 두 순위 파일 생성

배포용 소스 최상위에서 기존 ML 실행환경과 `scripts/`를 사용하고, 공식 학습과 같은 팀 `data-pipeline/`을 Python 검색 경로에 추가한다. 순위 생성은 177번 공식 모델의 `team-candidate-inputs-v1` 계산 경로를 사용한다. 미제출 native 리팩터링의 입력 버전을 공식 모델에 덧씌우지 않는다. 계산 함수는 기존 팀 코드를 읽고 호출하며 다른 담당자의 소스는 수정하지 않는다.

```text
python -B -m ml.rec_model.evaluation.generate_rankings --frozen frozen220 --model-folder completed177 --events events.sqlite --relations neighbors.json --interest-batches interest-batches.json --output rankings220
```

이 명령은 고정된 요청 ID·사용자·세션·시각과 이벤트 사본을 대조한다. 177번의 `prepare_team_training_context`로 요청별 후보를 한 번만 만들고, 같은 행렬을 규칙순과 LightGBM 결합순에 사용한다. 가격 0 결측, 현재 세션 제외, 전날 목록 선정·실시간 보충 기준도 같은 함수를 따른다. 구매 정답은 고정 요청 파일에서 받아 결과에 연결하며 후보 계산에 넣지 않는다.

결과 폴더에는 `rules.jsonl`, `hybrid.jsonl`, `comparison-evidence.json`을 쓴다. 상품 ID는 문자열이며 두 파일에서 후보 ID 순서·입력 행렬 해시(`input_sha256`)가 같아야 한다. 순위는 최대 10개이고 후보가 10개 미만이면 모두 기록한다. 실제 사용한 모델·정책·학습 요청 목록·고정 요청·상품 관계 테이블·이벤트 사본·배치 시각과 순위 생성 코드의 SHA-256을 함께 남긴다. 이미 있는 결과 폴더는 덮어쓰지 않는다.

### 채점과 판정

```text
python -B -m ml.rec_model.evaluation.ranking_modes --frozen frozen220 --rules rankings220/rules.jsonl --hybrid rankings220/hybrid.jsonl --evidence rankings220/comparison-evidence.json --model-folder completed177 --events events.sqlite --relations neighbors.json --interest-batches interest-batches.json --repeats 1000 --seed 20261116 --output ranking-comparison.json
```

`ranking_modes`는 기존 공통 채점 함수와 사용자 단위 재표집을 재사용한다. 후보·요청·사용자·세션·시각·정답·입력 해시가 다르거나, 누락·중복 요청, 모델·상품 관계 테이블·입력 코드의 불일치가 있으면 실패한다. 177번 `lineage.validate_bundle_lineage`를 사용하므로 기존 오프라인 모델의 버전 표기를 바꿔 대신 사용하지 않는다. 입력 표본은 학습 모델과 같은 공식 명단 버전·해시여야 한다.

비교 명령에도 순위 생성 때 읽은 `--events`, `--relations`, `--interest-batches`를 필수로 전달한다. 행동 자료와 연결된 `.manifest.json`, 상품 관계 테이블, 관심 목록의 실제 SHA-256을 생성 증빙의 `event_db_sha256`·`event_manifest_sha256`·`relation_sha256`·`interest_batches_sha256`과 대조한다. 행동 자료와 관계표는 고정 요청 명세의 `sources.index_sha256`·`relations.source_json_sha256`과도 같아야 한다. 누락·불일치 또는 채점 중 변경이 있으면 실패하고 결과 파일을 만들지 않는다. 원본 파일이나 기존 생성 증빙의 해시를 새 값으로 덮어써 맞추지 않는다.

출력은 NDCG@10·Recall@10과 결합순에서 규칙순을 뺀 차이, 사용자 단위 95% 신뢰구간, 요청·사용자 수, 증빙 해시와 T-RET-05 판정이다. 고정 명세의 기준은 `ml/retraining/targets.json`과 같아야 한다. 최소 표본은 같은 설정의 `T-RET-02.rec_purchase_requests`를 읽는다. 현재 값은 **구매 정답이 있는 요청 100건 이상**이며 전체 요청 수가 아니다. 100건 미만이면 지표가 좋아도 `keep_rules`, 사유는 `insufficient_requests`(표본 부족)다. 최소 건수 이상이고 정답 보유 사용자 2명 이상에서 NDCG 차이 구간 하한이 0보다 크며 Recall 하락이 1%p 이내일 때만 `recommend_hybrid`다. 나머지는 `keep_rules`이며, 최소 건수·실제 건수·통과 여부도 `T-RET-05.criteria`에 남긴다. 비교 명령 자체는 서비스 설정을 바꾸지 않는다. 서비스 반영은 아래 선택 자료와 호출 연결을 따로 검수한다.

로컬 과거 재생은 별도 브라우저 구매 입력이 없어 빈 목록을 가정한다. 실제 팀 API와 당시 모델·상품 관계 테이블 준비 시각은 `unverified`로 남긴다. 새 177번 모델이 아직 없으면 생성·T-RET-05 판정은 미확인이다. MLflow 실제 등록은 이 로컬 비교의 선행 조건이 아니다.

```text
python -B -m unittest ml.rec_model.evaluation.tests.test_ranking_modes ml.rec_model.evaluation.tests.test_generate_rankings
```

### 서비스 선택 자료 준비

```text
python -B -m ml.rec_model.serving_selection --comparison ranking-comparison.json --comparison-sha256 <검수한_보고서_SHA256> --model-folder completed177 --output serving-selection.json
```

이 명령은 검수 보고서·모델·학습 정책·입력 버전·기준값과 판정을 대조한 뒤 서비스 순위 선택 파일과 그 SHA-256을 출력한다. 원본 모델과 정책을 변경하지 않고 기존 출력도 덮어쓰지 않는다. 선택 파일에는 비교 보고서·모델·정책의 SHA-256과 관계표 버전을 넣는다. `keep_rules`를 `rules`로, `recommend_hybrid`를 `hybrid`로 연결한다. [ML 호출 연결과 응답 기록](../docs/TEAM_RECOMMENDATION_REQUEST.md#220번-평가-결과를-서비스-순위에-연결하기)을 따른다.

선택 자료 준비 성공은 서비스 설정 적용 완료가 아니다. API가 선택 자료를 읽어 `rank_selected_team_request`를 호출하고 실제 응답·기록에 선택한 순위가 남는지 확인한 뒤 220번 서비스 반영 완료를 판단한다. 결과 위치·판정·서비스 적용 확인 여부는 221번에도 인계한다. 추가 학습·MLflow 등록을 선택 자료 준비의 선행조건으로 추가하지 않는다.

```text
python -B -m unittest ml.rec_model.tests.test_serving_selection
```
