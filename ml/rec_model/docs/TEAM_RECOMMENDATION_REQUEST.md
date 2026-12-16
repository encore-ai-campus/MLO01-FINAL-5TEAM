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

**팀 API 연결은 미확인이다.** 이 보완 기준 dev의 `web/recommendation_api/online_ranking.py`는 `mode="hybrid"`를 명시하고 후보·입력 수를 예측기 호출에서 센다. 이 호출을 위 선택 경로에 연결하고 응답·기록에 실제 `ranking_mode`와 후보·입력 수를 사용해야 한다. 학습 정책의 LightGBM 표기는 그대로 유효하므로 이를 규칙순으로 고쳐 로더 검사를 우회하지 않는다. 이번 소스 변경은 ML 범위이며 API 소스·공용 배포 설정을 변경하지 않는다. ML 함수 시험 통과를 실제 팀 API 반영·로그 확인 완료로 표시하지 않는다.

## 재구성과 검증

모델의 `items[].item_id`는 정수이고 `rank`는 1부터 시작한다. 팀 API 경계에서 상품 ID를 문자열로 직렬화한다. 화면에서 실제로 보인 상품만 노출 로그의 `product_id`·`position`과 대조한다.

학습 쪽은 `ml.rec_model.price_inputs.team_training.prepare_team_training_request`로 한 요청을 재구성한다. 실제 일 배치의 `InterestBatch(cutoff, available_at)` 기록을 `interest_batches`로 전달한다. `cutoff`는 UTC 자정(자료 범위의 끝), `available_at`은 게시 시각이다. 읽기 시각보다 먼저 공개된 판본 중 가장 최근 기준일의 7일 이력에서 최신 20개와 조건을 충족한 최대 10개를 선정한다. 같은 시각의 원본은 파티션·오프셋 순서로 전달한다. 선정 뒤 요청 세션 몫을 빼고, 배치가 덮지 않은 전일·당일 실시간 이력을 합친다. 빈자리를 재보충하거나 합친 목록을 다시 자르지 않는다. 공개된 배치가 없음을 확인한 경우 빈 시퀀스를 전달한다. 배치 이력을 모르면 실측 일치 여부는 미확인이다.

행동 직후 호출을 재구성할 때는 `feature_read_at`을 생략한다. 학습 입력은 지정한 행동에서 끝난다. 홈 재진입에는 재생 시각이 마지막 행동과 같아도 `feature_read_at`을 전달한다. 입력에는 그 피처 읽기에서 실제로 반영된 행만 시간·원본 순서대로 넣는다. 같은 시각에 다른 브라우저에서 장바구니에 담았다면 읽기 전에 반영된 경우에만 보충에 쓰인다. 호출 시각만으로는 읽기 전후를 구별할 수 없어 재구성 자료는 요청이 읽은 리비전과 대조한다. 현재 세션에 더 최근 행동이 이미 반영됐다면 이전 이벤트 ID로 재구성하면 오류가 난다. 브라우저 구매 상품도 같은 읽기 시점의 목록을 제공한다.

저장소 최상위에서 가상 입력으로 비교하는 명령이다.

```text
python -B -m unittest ml.rec_model.tests.test_team_training_parity ml.rec_model.tests.test_team_session_ids ml.rec_model.tests.test_team_prior_interest
```

182번 인계 라이브러리의 `read_session_features`는 `session.features`에 Redis에 저장된 피처를, `session.recent_viewed_products`에 최근 상품 ID를 최대 20개 반환한다. 사용자 구매 이력은 로그인한 사용자의 `purchase_history.items`에서 확인한다. 반환 형식에는 전체 세션 행동과 브라우저 구매 목록이 없다. `browser_purchases`는 호출에 사용한 별도 자료에서 확인한다. 최근 상품 ID만으로는 상품별 반복 조회 수·세션 첫 행동 시각·전체 행동 수를 복원할 수 없다. 팀 API에서 어떤 자료로 `current_events`를 구성하는지는 반복 조회가 있는 요청의 읽기 응답과 호출 입력을 함께 확인한다. 공식 Redis 세션 피처 키는 PM 용어집의 `rec:feat:session:{세션 ID}`다. 182번 ZIP은 클라이언트에 `feat:session:{세션 ID}`를 넘긴다. 팀 연결에서는 클라이언트가 접두어를 적용하는지 또는 라이브러리가 공식 키를 직접 조회하는지 실제 키와 반환 리비전으로 확인한다.

피드백 메시지의 `feature_revision`은 읽은 피처 리비전 원값이고, `feature_as_of_at`은 사용한 배치 피처의 기준 시각이다. 마지막 행동의 발생 시각 `occurred_at`과 홈의 피처 읽기 시각은 각각 기록한다.

팀에서 확인할 대상은 실제 읽기 응답을 위 입력으로 변환한 값, 요청 때 사용한 준비 완료 관계표, HTTP 응답·로그의 순위와 이유·버전, 당일 관심 목록의 날짜별 리비전이다. 시험용 버전 문자열과 실제로 적재한 모델 파일의 SHA-256은 각각 기록한다.
