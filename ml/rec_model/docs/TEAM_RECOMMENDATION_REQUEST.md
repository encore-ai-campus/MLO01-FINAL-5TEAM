# 팀 추천 요청의 입력과 반환값

`ml.rec_model.inference.rank_team_request`는 호출자가 고정한 상품 상태, 관계표 조회기, 추천 묶음과 요청 시점의 세션 이력을 받아 최대 10개 상품의 순서와 이유를 계산한다. [추천 실행 안내](../README.md)에 따라 저장소 루트에서 `data-pipeline/`을 Python 검색 경로에 추가한다. 후보 생성, 기본 순위와 LightGBM 결합에는 저장소의 기존 함수를 사용한다.

행동 직후 추천을 호출하는 경우는 조회와 장바구니 담기다. 구매 직후 홈으로 돌아오면 마지막 구매 행동과 홈의 피처 읽기 시각(`feature_read_at`)을 전달한다. 학습용 재구성에도 같은 두 값을 사용한다. 상세 조회에서는 현재 상품을 제외한다. 홈을 다시 연 HTTP 요청에서는 백엔드가 읽은 피처 리비전과 마지막으로 반영한 행동을 확인해 같은 요청의 응답과 대조한다. 마지막 행동 뒤에 홈을 다시 열면 화면 요청의 재생 시각을 UTC 초 단위 `feature_read_at`으로 전달한다. 집계의 `as_of`는 이 읽기 시각과 같아야 한다. 행동 직후 호출에서 생략하면 행동 시각을 쓴다. 원래 이벤트 ID와 시각은 그대로 유지하고, 경과 시간·상품별 시간 간격·관계 점수의 시간 감쇠는 읽기 시각으로 계산한다. 최초 홈의 인기 목록과 상세 조회의 추천 목록은 따로 기록한다.

| 호출자가 전달할 값 | 적용 기준 |
| --- | --- |
| 현재 세션 행동 `current_events` | 팀 세션 ID가 같은 행동을 원본 순서대로 주고, 요청 행동으로 끝낸다. 도중 로그인이나 UTC 자정은 세션을 나누지 않는다. 학습 재구성과 호출 모두 요청 시점까지의 재생 세션에 서로 다른 사용자 ID가 있으면 후보 생성 전에 중단한다. 웹·부하 시험의 브라우저 세션에서는 로그인 사용자가 바뀔 수 있다. |
| 이전 세션 집계 `prior_interest` | `TeamPriorInterest`에 사용자 ID·세션 ID·기준 이벤트 ID·피처 읽기 시각과 상품별 조회 수·장바구니 여부·마지막 행동 시각을 넣는다. 읽기 시점의 이전 세션 몫만 전달하고, 비로그인은 빈 집계를 사용한다. |
| 구매 이력 | 로그인 시 `user_purchases`와 `browser_purchases`의 합집합을, 비로그인 시 브라우저 구매 목록을 제외한다. 홈의 마지막 행동이 구매이면 두 경우 모두 `current_events`에 포함된 구매 상품 전체를 추가로 제외한다. 구매 상품 ID는 정수와 숫자 문자열을 받는다. |
| 관계표와 모델 | `relations.version` 및 `get_many(item_ids)`를 제공하는 고정된 조회기를 받는다. 한 요청에서 이웃을 한 번 조회하고, 이전 세션 상품을 보충할 때도 같은 결과를 쓴다. 기본 모드는 `rules`다. `hybrid`는 호출 시작 때 고정한 `booster`와 `ranker_version`이 필요하다. `rec_model_version`에는 실제 사용한 묶음 버전을 넣는다. |

각 추천 항목은 `item_id`, `rank`, `reason`을 담는다. 함께 반환하는 `ranking_mode`, `retriever_version`, `rec_model_version`, `ranker_version`으로 사용한 경로를 확인한다. 규칙순의 `ranker_version`은 `None`이다. `rules`는 `cart_recent_purchase_popularity`, `hybrid`는 `protected_interest_then_lightgbm`을 반환한다. 선택한 방식과 정책 파일의 표기가 다르면 관계표를 조회하기 전에 오류를 낸다. 이전 세션으로 보충 자격을 얻어도 현재 세션·관계표 후보와 결합한 뒤 실제 순서를 정한다.

## 추천 이유의 성립 조건

| 확인 순서 | 후보에 실제로 남은 출처와 조건 | 응답의 `reason` |
|---|---|---|
| 1 | `session_interest` · 요청 세션의 관심 상품으로 후보에 포함 | 이번 세션에서 관심을 보인 상품 |
| 2 | `prior_visit_interest` · 이전 세션 몫에서 장바구니에 담았거나 두 번 이상 조회해 보충 후보로 포함 | 이전 세션에서 관심을 보인 상품 |
| 3 | `cf` · 고정한 관계표에서 찾은 이웃 상품으로 포함 | 최근 관심 상품과 함께 관심받은 상품 |
| 4 | `purchase_popular` · 구매 인기 목록에서 포함 | 최근 구매 인기 상품 |
| 5 | `catalog_fallback` · 후보가 부족해 관측 상품 목록에서 포함 | 추천 정보가 부족해 상품 목록에서 보충 |

규칙순과 LightGBM 결합순 모두 위에서 처음 일치하는 문구 한 개를 반환한다. 인식할 수 있는 출처가 하나도 없으면 오류로 처리한다.

## 220번 평가 결과를 서비스 순위에 연결하기

검수된 비교 결과는 [서비스 선택 함수](../serving_selection.py)의 `prepare_selection`에 보고서 SHA-256과 실제 모델 폴더를 전달해 서비스 순위 선택 자료로 만든다. 같은 모델·학습 정책·학습 코드·입력 버전·기준값을 대조하고 T-RET-05를 재판정한다. `keep_rules`는 `mode=rules`, `recommend_hybrid`는 `mode=hybrid`다. 학습한 `policy.json`의 `demo_ranking_mode`나 저장 모델·학습 보고서 체크섬은 바꾸지 않는다.

호출자는 검수한 선택 파일을 `read_selection(path, expected_sha256)`으로 읽고, 요청에 고정한 모델·정책 SHA-256과 관계표 버전을 `rank_selected_team_request`에 전달한다. 이 함수는 기존 `rank_team_request`의 규칙순 또는 결합순을 선택한다. 다른 모델·정책·관계표용 선택 자료와 호출자가 덮어쓴 `mode`는 후보 조회 전에 거부한다. 선택 자료가 없거나 잘못되면 결합순을 임의 선택하지 않고 오류를 반환하므로 API의 기존 대체 응답 절차를 사용한다.

```python
from ml.rec_model.serving_selection import read_selection, rank_selected_team_request

selection = read_selection(selection_path, reviewed_selection_sha256)
result = rank_selected_team_request(
    selection, state, event, relations,
    model_sha256=pinned_model_sha256, policy_sha256=pinned_policy_sha256,
    rec_model_version=pinned_rec_version, ranker_version=pinned_ranker_version,
    booster=loaded_ranker, **request_inputs,
)
```

`keep_rules`는 LightGBM 점수를 호출하지 않는다. 응답의 `ranking_mode`는 `cart_recent_purchase_popularity`, `ranker_version`은 `None`이며 추천 목록·이유·묶음 버전·관계표 버전은 실제 사용한 값이다. `candidate_count`와 `feature_count`는 순위 방식과 관계없이 실제 후보 행렬에서 계산한다. 후보가 10개 미만이면 그만큼, 10개를 넘으면 상위 10개를 반환한다.

현재 `web/recommendation_api/online_ranking.py`는 `rank_selected_team_request`를 호출한다. 팀 환경에서 사용한 버전과 화면 응답은 배포한 이미지 및 해당 요청 로그로 별도 확인한다.

## 287번 시연 화면의 가격 확인

- 홈·목록의 개인화 요청에서 백엔드는 재생 시각까지 관측한 최신 상품 정보를 읽고 `personalized_only=True`로 호출한다. ML은 관심 이력이나 양의 관계 점수가 있는 후보에서 현재 표시 가격이 양수인 상품만 기존 순서대로 남긴다. 과거에 장바구니에 담았을 때의 가격으로 대체하지 않는다.
- 가격이 0이거나 비어 있는 상품을 먼저 빼고 뒤 순위의 유효한 후보로 최대 10개까지 채운다. 정책 한도가 더 작으면 해당 한도까지만 반환한다. 남은 후보가 없으면 빈 목록을 반환한다. 화면 순위는 1부터 다시 매긴다. `candidate_count`는 가격을 거르기 전 모델 입력 행 수다. 학습 입력 18개, 구매 정답, 일반 순위, 인기 목록과 장애 시 대체 응답은 변경하지 않는다.
- 상세의 ‘다른 고객이 함께 본 상품’은 백엔드 `detail_recommendations.recommend_detail`이 직접 만든다. 해당 경로에서는 현재 상품과 구매 상품을 제외한 뒤 `ml.rec_model.inference.has_display_price(catalog[pid]['price'])`가 참인 이웃만 기존 관계 순서로 담아야 한다. 이 연결과 팀 API 확인은 남아 있다.

화면별로 같은 요청·구매 정답·모델·관계표·순위 방식을 고정한다. `ml.rec_model.evaluation.comparison.compare_display_prices`에 `(request, ordered_ids, catalog)`를 요청마다 한 번씩 전달한다.

- `request`에는 `request_id`, `user`, `eligible_purchase_ids`, `rec_model_version`, `retriever_version`, `ranking_mode`, `feature_read_at`을 넣는다.
- `ordered_ids`에는 화면별 제외 조건을 적용하고 가격 필터와 10개 제한을 적용하기 전의 전체 순위를 넣는다. 같은 단계에서 기록한 `candidate_ids`와 `ranked_ids`가 있으면 각각 후보 집합과 상위 10개 순서도 대조한다. 모델 입력 전체의 `candidate_count`나 상위 10개만으로 뒷순위를 추정하지 않는다.
- ML 재구성 중 개인화 후보의 전체 순서는 `rank_team_request(..., personalized_only=True, inspect_display_order=orders.append)`로 한 요청씩 수집할 수 있다. `orders`는 로컬 검수용 목록이며 원소는 가격을 거르기 전의 순서가 고정된 튜플이다. 기본 API 응답에는 추가하지 않는다. 백엔드에서 별도로 제외한 상품이 있다면 비교 시점의 제외 대상과 순서가 맞는지 원본으로 대조한다.
- 제출 전에는 같은 화면의 요청·정답·카탈로그를 묶은 JSONL을 준비해 `python -m ml.rec_model.evaluation.display_prices --input <파일> --sha256 <원본 해시> --basis <personalized 또는 product_relations>`로 대조한다. 각 행에 위 요청 필드와 `recommendation_basis`, `ordered_ids`, `candidate_ids`, `ranked_ids`, `catalog`가 필요하다. 상위 10개 비교용이며 더 작은 한도의 응답과 혼합하지 않는다. `after_coverage`는 10개, 1~9개, 빈 목록과 뒷순위 보충 건수를 구분한다.
- 실제 응답이 있으면 같은 행의 `response`에 원문을 연결한다. 정상 여부, 시각·버전·요청, 순서·순위·가격이 모두 맞을 때만 `checked_responses`에 센다. 상세 API는 `ranking_mode=item_neighbors`로 경로를 구분한다. 원문이 없으면 필터 전후 재계산만 가능하다. 팀 화면에서 가격 없는 상품이 0건이었다고 보고하려면 실제 응답의 검수 건수와 대상 요청 수가 일치해야 한다.
- `catalog`는 상품 ID별 `price`와 `as_of`를 포함한다. 두 시각은 UTC 초 단위 정수다. 표시 가격이 없는 경우도 관측 시각과 가격 값(0 또는 빈 값)을 명시한다. 상품 기록이나 가격 필드가 빠졌거나 관측 시각이 읽기 시각보다 늦으면 비교를 중단한다.

후보 또는 구매 정답의 상품 ID가 비어 있거나 공백뿐이면 비교를 중단한다. 구매 정답 목록이 비어 있는 요청은 전체 요청 수에만 포함한다. 구매 정답이 있는 요청 수(`with_truth`)를 공통 분모로 Recall@10과 NDCG@10을 비교한다. 추천이 비어도 구매 정답이 있으면 0점으로 포함한다. 가격 필터의 효과는 같은 요청의 가격 필터 전후 순위를 비교해 측정한다. 상위 10개만 저장된 자료는 원본 시점의 전체 후보를 재구성한 뒤 비교한다. 재구성 결과와 시연 API 응답 검수 결과는 구분해 기록한다.

```text
python -B -m unittest ml.rec_model.tests.test_display_prices
```

## 재구성과 검증

모델의 `items[].item_id`는 정수이고 `rank`는 1부터 시작한다. 팀 API 경계에서 상품 ID를 문자열로 직렬화한다. 화면에서 실제로 보인 상품만 노출 로그의 `product_id`·`position`과 대조한다.

학습 쪽은 `ml.rec_model.price_inputs.team_training.prepare_team_training_request`로 한 요청을 재구성한다. 실제 일 배치의 `InterestBatch(cutoff, available_at)` 기록을 `interest_batches`로 전달한다. `cutoff`는 UTC 자정(자료 범위의 끝), `available_at`은 게시 시각이다. 읽기 시각보다 먼저 공개된 판본 중 가장 최근 기준일의 7일 이력에서 최신 20개와 조건을 충족한 최대 10개를 선정한다. 같은 시각의 원본은 파티션·오프셋 순서로 전달한다. 선정 뒤 요청 세션 몫을 빼고, 배치가 덮지 않은 전일·당일 실시간 이력을 합친다. 빈자리를 재보충하거나 합친 목록을 다시 자르지 않는다. 공개된 배치가 없음을 확인한 경우 빈 시퀀스를 전달한다. 배치 이력을 모르면 실측 일치 여부는 미확인이다.

행동 직후 호출을 재구성할 때는 `feature_read_at`을 생략한다. 학습 입력은 지정한 행동에서 끝난다. 홈 재진입에는 재생 시각이 마지막 행동과 같아도 `feature_read_at`을 전달한다. 입력에는 그 피처 읽기에서 실제로 반영된 행만 시간·원본 순서대로 넣는다. 같은 시각에 다른 브라우저에서 장바구니에 담았다면 읽기 전에 반영된 경우에만 보충에 쓰인다. 호출 시각만으로는 읽기 전후를 구별할 수 없어 재구성 자료는 요청이 읽은 리비전과 대조한다. 현재 세션에 더 최근 행동이 이미 반영됐다면 이전 이벤트 ID로 재구성하면 오류가 난다. 브라우저 구매 상품도 같은 읽기 시점의 목록을 제공한다.

저장소 최상위에서 가상 입력으로 비교하는 명령이다.

```text
python -B -m unittest ml.rec_model.tests.test_display_prices ml.rec_model.tests.test_team_training_parity ml.rec_model.tests.test_team_session_ids ml.rec_model.tests.test_team_prior_interest
```

현재 팀 소스의 `read_session_features`는 세션 피처와 최근 상품 외에 `current_events`, `browser_purchase_history`, `browser_purchases`를 반환한다. 로그인한 사용자의 구매 이력은 `purchase_history`에서 읽는다. 추천 API는 현재 세션 행동의 순서와 요청 시점을 검사하고, 처리 위치에 맞춰 사용자·브라우저 구매 목록을 구한 뒤 `current_events`, `user_purchases`, `browser_purchases`를 추천 함수에 전달한다.

기존 182번 인계 ZIP에는 전체 행동과 브라우저 구매 목록이 없었다. 최근 상품 최대 20개로 반복 조회 수·첫 행동 시각·전체 행동 수를 복원하지 않는다. 실제 배포 검수에서는 동일한 반복 조회 요청의 읽기 응답과 추천 입력, Redis의 공식 키 `rec:feat:session:{세션 ID}`와 피처 리비전을 대조한다. 코드 연결만으로 배포 결과를 확정하지 않는다.

피드백 메시지의 `feature_revision`은 읽은 피처 리비전 원값이고, `feature_as_of_at`은 사용한 배치 피처의 기준 시각이다. 마지막 행동의 발생 시각 `occurred_at`과 홈의 피처 읽기 시각은 각각 기록한다.

팀에서 확인할 대상은 실제 읽기 응답을 위 입력으로 변환한 값, 요청 때 사용한 준비 완료 관계표, HTTP 응답·로그의 순위와 이유·버전, 당일 관심 목록의 날짜별 리비전이다. 시험용 버전 문자열과 실제로 적재한 모델 파일의 SHA-256은 각각 기록한다.
