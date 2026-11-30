# 팀 추천 요청의 입력과 반환값

`ml.rec_model.inference.rank_team_request`는 호출자가 고정한 상품 상태, 관계표 조회기, 추천 묶음과 요청 시점의 세션 이력을 받아 최대 10개 상품의 순서와 이유를 계산한다. [추천 실행 안내](../README.md)에 따라 저장소 루트에서 `data-pipeline/`을 Python 검색 경로에 추가한다. 후보 생성, 기본 순위와 LightGBM 결합에는 저장소의 기존 함수를 사용한다.

입력 행동은 처리가 끝난 조회 또는 장바구니 담기다. 상세 조회에서는 현재 상품을 제외한다. 홈을 다시 연 HTTP 요청에서는 백엔드가 읽은 피처 리비전과 마지막으로 반영한 행동을 확인해 같은 요청의 응답과 대조한다. 최초 홈의 인기 목록과 상세 조회의 추천 목록은 따로 기록한다.

| 호출자가 전달할 값 | 적용 기준 |
| --- | --- |
| 현재 세션 행동 `current_events` | 팀 세션 ID가 같은 행동을 원본 순서대로 주고, 요청 행동으로 끝낸다. 도중 로그인이나 UTC 자정은 세션을 나누지 않는다. 학습 재구성과 호출 모두 요청 시점까지의 재생 세션에 서로 다른 사용자 ID가 있으면 후보 생성 전에 중단한다. 웹·부하 시험의 브라우저 세션에서는 로그인 사용자가 바뀔 수 있다. |
| 이전 세션 집계 `prior_interest` | `TeamPriorInterest`에 사용자·세션·요청 행동 번호·시각과 상품별 조회 수·장바구니 여부·마지막 행동 시각을 넣는다. 읽기 시점의 이전 세션 몫만 전달하고, 비로그인은 빈 집계를 사용한다. |
| 구매 이력 | 로그인한 경우 `user_purchases`와 `browser_purchases`의 합집합, 비로그인은 브라우저 구매 상품만 제외한다. 상품 번호는 숫자 및 숫자 문자열을 받는다. |
| 관계표와 모델 | `relations.version` 및 `get_many(item_ids)`를 제공하는 고정된 조회기를 받는다. 기본 모드는 `rules`다. `hybrid`는 호출 시작 때 고정한 `booster`와 `ranker_version`이 필요하다. `rec_model_version`에는 실제 사용한 묶음 버전을 넣는다. |

각 추천 항목은 `item_id`, `rank`, `reason`을 담는다. 함께 반환하는 `ranking_mode`, `retriever_version`, `rec_model_version`, `ranker_version`으로 사용한 경로를 확인한다. 규칙순의 `ranker_version`은 `None`이다. `rules`는 `cart_recent_purchase_popularity`, `hybrid`는 `protected_interest_then_lightgbm`을 반환한다. 선택한 방식과 정책 파일의 표기가 다르면 관계표를 조회하기 전에 오류를 낸다. 이전 세션으로 보충 자격을 얻어도 현재 세션·관계표 후보와 결합한 뒤 실제 순서를 정한다.

## 추천 이유의 성립 조건

| 확인 순서 | 후보에 실제로 남은 출처와 조건 | 응답의 `reason` |
|---|---|---|
| 1 | `session_interest` · 요청 세션의 관심 상품으로 후보에 포함 | 이번 방문에 관심을 보인 상품 |
| 2 | `prior_visit_interest` · 이전 세션 몫에서 장바구니에 담았거나 두 번 이상 조회해 보충 후보로 포함 | 이전 방문에 관심을 보인 상품 |
| 3 | `cf` · 고정한 관계표에서 찾은 이웃 상품으로 포함 | 최근 관심 상품과 함께 관심받은 상품 |
| 4 | `purchase_popular` · 구매 인기 목록에서 포함 | 최근 구매 인기 상품 |
| 5 | `catalog_fallback` · 후보가 부족해 관측 상품 목록에서 포함 | 추천 정보가 부족해 상품 목록에서 보충 |

규칙순과 LightGBM 결합순 모두 위에서 처음 일치하는 문구 한 개를 반환한다. 인식할 수 있는 출처가 하나도 없으면 오류로 처리한다.

## 재구성과 검증

모델의 `items[].item_id`는 정수이고 `rank`는 1부터 시작한다. 팀 API 경계에서 상품 ID를 문자열로 직렬화한다. 화면에서 실제로 보인 상품만 노출 로그의 `product_id`·`position`과 대조한다.

학습 쪽은 `ml.rec_model.price_inputs.team_training.prepare_team_training_request`로 한 요청을 재구성한다. 전날까지의 최신 20개와 추가 최대 10개를 먼저 고른다. 요청 세션의 행동을 빼고 오늘 앞선 세션을 더한다. 전날 목록을 다시 채우거나 합친 목록을 다시 30개로 자르는 단계는 없다. 재구성에도 같은 시점의 브라우저 구매 상품을 제공한다.

저장소 최상위에서 가상 입력으로 비교하는 명령이다.

```text
python -B -m unittest ml.rec_model.tests.test_team_training_parity ml.rec_model.tests.test_team_session_ids ml.rec_model.tests.test_team_prior_interest
```

팀에서 확인할 대상은 실제 읽기 응답을 위 입력으로 변환한 값, 요청 때 사용한 준비 완료 관계표, HTTP 응답·로그의 순위와 이유·버전, 당일 관심 목록의 날짜별 리비전이다. 시험용 버전 문자열과 실제로 적재한 모델 파일의 SHA-256은 각각 기록한다.
