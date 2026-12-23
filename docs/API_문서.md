# 실시간 상품 추천 · 구매 전환 예측 API 문서

| 항목 | 내용 |
|---|---|
| 대상 서비스 | 전자상거래 실시간 상품 추천 및 구매 전환 예측 서비스 |
| 관련 요구사항 | 추천·구매 전환 예측 API, 노출·클릭·예측 기록, 저장소 장애 대응, 쿠폰 안내 |
| 기준일 | 2026-12-11 (`dev` `699a3c2c84ff3321960e1e4cd52a847d3be87370` 코드 대조) |
| 추천 화면 개정 | 2026-12-19 · 화면 시계, 행동과 노출·클릭, 추천 요청·응답, 반영 확인, 쿠폰 조회와 예측 재시도는 `dev` [`6938097`](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/tree/6938097/web) 기준 |

---

## 1. 개요 및 호출 경계

서비스 API는 브라우저가 호출하는 **화면 API(Django)** 와 클러스터 내부에서만 호출하는 **내부 API(FastAPI)** 로 나뉩니다.

| 구분 | 화면 API | 내부 API | 호출 주체 | 기본 제한 시간 |
|---|---|---|---|---|
| 추천(홈·목록) | `GET /api/recommendations/` | `POST /internal/recommendations` | 브라우저 → Django → FastAPI | Django 연결 2초 / 읽기 5.5초, FastAPI 4.5초 |
| 추천(상세) | `GET /api/recommendations/` | `POST /internal/recommendations/detail` | 브라우저 → Django → FastAPI | Django 연결 2초 / 읽기 5.5초, FastAPI 4.5초 |
| 구매 전환 예측 | — | `POST /internal/conversion-predictions` | 예측 요청 처리 작업 → FastAPI | FastAPI 5초 |
| 반영 확인 | `GET /api/screen/reflection/` | `POST /internal/screen/reflection` | 브라우저 → Django → FastAPI | Django 읽기 2초, FastAPI 4.5초 |
| 쿠폰 조회 | `POST /api/screen/coupon/` | `POST /internal/screen/coupon` | 브라우저 → Django → FastAPI | Django 읽기 5.5초, FastAPI 4.5초 |
| 모델 버전 조회 | — | `GET /internal/model-version/{name}` | 재학습 작업·운영 점검 → FastAPI | — |

### 1.1 공통 보안·추적·버전 고정 규칙

- **내부망 비공개 및 인증:** `/internal/*` 경로는 클러스터 내부에만 공개하며 OpenAPI 문서를 비활성화합니다(`openapi_url=None`). 모든 `/internal/*` 호출에는 비밀 파일(`/run/secrets/recommendation_token`)과 일치하는 `Authorization: Bearer <token>` 헤더가 필수입니다.
- **요청 추적 ID (`X-Request-ID`):** 내부 API는 수신한 UUID를 모든 응답 헤더 `X-Request-ID`로 반환합니다. 헤더가 없으면 서버가 UUID v4를 발급하고, UUID 형식이 잘못되면 `422`를 반환합니다.
- **요청 단위 모델 버전 고정:** 추천 요청은 인증과 동시 처리 한도 확인, 요청 본문 검증을 거쳐 메모리 내 추천 모델 묶음 참조를 한 번 고정해 응답 완료까지 유지합니다.
- **캐시 금지:** 화면 API 3종(`recommendations`, `reflection`, `coupon`)과 CSRF 갱신 응답은 캐시하지 않으며(`@never_cache`), `/internal/model-version/{name}`은 `Cache-Control: no-store`를 반환합니다.

### 1.2 화면 시계와 재생 실행 ID

Django는 시계 조회가 필요할 때 한 요청에서 Redis의 `TIME`과 `rec:clock:current`를 함께 읽고 그 결과나 읽기 실패를 재사용합니다. 화면 서버의 `SCREEN_BEHAVIOR_SCOPE`가 기준 시각과 행동 토픽을 정합니다. 브라우저가 이 값을 지정하지 않습니다.

| 설정과 상태 | 화면의 기준 시각과 실행 ID | 행동 전송과 세션 조회 |
|---|---|---|
| `auto`(기본값)에서 `replaying` 또는 `operator_paused` | 재생 시각(`replay_time_utc`)과 해당 `replay_run_id` | `rec_behavior`, Redis DB 0 |
| `auto`에서 시계 키가 비었거나 `no_replay` | 화면 서버의 현재 UTC, 실행 ID는 `null` | `rec_behavior_live`, Redis DB 1 |
| `live` | 배경 재생·일 배치 대기 중에도 Redis에서 관측한 실제 UTC, `no_replay`, 실행 ID는 `null` | `rec_behavior_live`, Redis DB 1 |

- `auto`의 `waiting_daily_batch`에서는 새 화면 행동과 노출·클릭을 접수하지 않습니다. 반영 확인은 `unavailable`, 유효한 토큰을 사용한 쿠폰 조회는 `prediction_id=null`로 응답합니다.
- `live`도 Redis 시각을 읽어야 합니다. 시계 읽기 실패와 잘못된 설정값은 시계 조회 실패로 처리합니다. 추천 요청은 `clock_unavailable` 상태를 전달하며 Redis 시간 초과에는 `clock_failure_reason="redis_timeout"`을 추가합니다. 반영 확인과 쿠폰 조회의 실패 응답은 4~5절을 따릅니다.
- 실제 시각 행동의 Kafka 수신 확인에는 `replay_run_id=null`이 들어갑니다. 반영 확인은 DB 1에 기록한 작업의 실행 ID로 처리 위치를 대조합니다. 내부 쿠폰 조회에는 반영 확인 응답의 `writer_run_id`를 사용합니다.

### 1.3 화면 행동과 추천 노출·클릭의 연결

아래 요청은 모두 JSON과 CSRF 검증이 필요합니다. `raw_session_id`는 `web-` 뒤에 쿠키의 `web_session_id`를 붙인 값입니다. 노출·클릭은 재생 여부와 관계없이 `rec_feedback`에 기록합니다.

| 화면 API | 요청 본문과 확인할 결과 |
|---|---|
| `POST /api/behavior/view/`, `POST /api/behavior/cart/` | `raw_session_id`, `event_id`(`web:<UUID v4>`), `sequence`(`1..2^53-1` 정수), `product_id`(양의 정수 문자열)를 보냅니다. 담기는 같은 이벤트 ID로 저장한 담기 내역이 필요합니다. 응답에는 행동 ID·순번과 Kafka 수신 위치가 있습니다. |
| `POST /api/behavior/purchase/` | `checkout_id`(UUID v4), `raw_session_id`, `mode`, `cart_revision`, `items`를 보냅니다. 상품별로 `event_id`, 연속된 `sequence`, 서로 다른 `product_id`, 양의 정수 `quantity`를 씁니다. `direct`는 리비전이 `null`이고 한 상품 한 개, `cart`는 리비전이 0 이상이고 최대 200종입니다. 상품별 수신 위치는 `receipts`에서 확인합니다. `code="purchase_completed"`로 구매만 완료된 경우에는 행동 수신을 추정하지 않습니다. |
| `POST /api/feedback/impression/` | `raw_session_id`, `log_id`(UUID v4), 같은 값의 `impression_id`, 추천의 `request_id`, `product_id`, `position`(1~10), `is_fallback`(불리언)을 보냅니다. 모델 버전과 피처 정보는 선택 항목입니다. |
| `POST /api/feedback/click/` | 새 `log_id`와 원래 노출의 `impression_id`, `request_id`, `raw_session_id`, `product_id`, `position`을 보냅니다. 노출 전용 필드는 제외합니다. 서버의 형식 검증과 별도로 수집된 두 기록의 상품·순위 일치를 확인합니다. |

**로그인 전환과 재전송 · #257 로컬 변경**

로그인한 화면은 행동·피드백을 보낼 때 화면에 발급된 로그인 범위를 `X-Login-Scope`로 전달합니다. 다른 탭에서 새로 로그인한 경우 이전 화면의 요청은 `403 login_scope_mismatch`로 거절합니다. 이전 화면의 대기열을 중단하고 새로고침합니다. 새 계정의 CSRF 토큰으로 이전 행동을 다시 보내지 않습니다.

**홈 탐색 노출과 클릭 · #264 로컬 변경**

화면 서버는 탐색이 켜진 재생 중 또는 운영자 일시정지 상태의 홈 개인화 요청에만 내부 헤더 `X-Home-Exploration: 1`을 붙입니다. 추천 API에서도 탐색이 켜져 있어야 추첨할 수 있습니다. 일반 노출·클릭은 기존 형식 2를 유지합니다.

- 실제로 추첨된 10번째 카드에는 `is_exploration=true`, `impression_id`, `exploration_token`이 추가됩니다. 브라우저는 노출과 연결 클릭에 이 세 값을 그대로 보냅니다. 노출에는 발급 당시 모델 버전을 포함합니다.
- 화면 서버는 서명과 노출 정보를 검증하고, 해당 두 메시지에만 형식 3과 탐색 표시를 적용합니다. 서명 토큰은 메시지에 넣지 않습니다. 새 추첨을 끈 뒤에도 이미 발급한 유효한 표시는 유지합니다.

행동 수신 확인의 `replay_run_id`, `partition`, `offset`을 각각 2.1절 `last_action_position`의 `run_id`, `partition`, `offset`에 넣습니다. 노출·클릭 수신 확인의 `log_id`와 위치는 별도로 관리합니다. Kafka 수신만으로 Redis 반영이나 학습 입력 포함 여부를 판단할 수 없습니다. HTTP `503`으로 전송 결과가 불확실하면 원래 본문과 이벤트 ID·로그 ID를 유지하고, 구매는 같은 `checkout_id`를 사용해 재시도합니다.

---

## 2. 추천 API

### 2.1 화면 API: `GET /api/recommendations/`

브라우저가 추천 카드를 요청할 때 Django가 화면 문맥과 1.2절의 시계 정보를 붙여 내부 추천 API를 호출합니다. 서명된 화면 문맥에 `at`에서 가져온 `catalog_at`이 있으면 시간대가 명시되고 현재 기준 시각을 넘지 않는 값만 추천의 `replay_at`과 상품 표시 기준으로 사용합니다. 반영 확인과 쿠폰 조회는 원래 시계 값을 사용합니다. `home`, `list`, `detail` 화면에서 호출하며 `cart` 화면은 `403`으로 거부합니다.

| 위치 | 이름 | 필수 | 형식 및 검증 규칙 |
|---|---|---|---|
| Cookie | `deskroom_session` | 조건부 | 서명 장바구니 세션 쿠키 |
| Cookie | `web_session_id` | 조건부 | UUID v4 문자열 |
| Header | `X-Recommendation-Context` | 선택 | 서명 페이지 문맥 토큰(유효기간 30일) |
| Header | `X-Action-Checkpoint` | 선택 | 1024자 이하 JSON 문자열 |
| Header | `X-Recommendation-Mode` | 선택 | `"popular"` 지정 시 인기 목록 모드 |
| Header | `X-Recommendation-Purpose` | 선택 | `"home_popular"` 지정 시 홈 인기 영역 모드 |

- **쿠키·문맥 조합 규칙:** `X-Recommendation-Context`와 `X-Action-Checkpoint`를 둘 다 생략하면 빈 문맥(`{}`)으로 호출할 수 있습니다. 두 헤더 중 하나라도 보내면 유효한 `X-Recommendation-Context`와 쿠키(`deskroom_session`, `web_session_id`)가 필요합니다. 이 조건을 만족하지 않으면 `403`을 반환합니다. `X-Recommendation-Context`와 쿠키가 유효한 상태에서 `X-Action-Checkpoint`가 빠지거나 1024자를 넘거나 형식이 틀리면 `400`을 반환합니다. `X-Action-Checkpoint`는 `{"pending": bool, "last_action_position": {"run_id": str | null, "partition": int, "offset": int} | null}` 키만 허용합니다. 위치 객체의 `run_id`는 `null` 또는 1~255자 문자열이고, `partition`은 `0..2^31-1`, `offset`은 `0..2^63-1` 범위의 정수입니다.
- **홈 인기 영역(`X-Recommendation-Purpose`):** 값은 `"home_popular"`만 허용하며, 다른 값이면 `400`을 반환합니다. 서명된 `home` 문맥과 `popular_only=true`가 필요하며 조건이 맞지 않으면 `403`을 반환합니다. 브라우저는 `X-Recommendation-Mode: popular`를 함께 보냅니다. 실시간 추천이 제한된 경우에는 Django가 인기 목록 모드를 설정합니다. 응답에서는 `price > 0`인 유한 숫자 가격 상품만 남겨 반환합니다.
- **화면별 내부 분기 및 변환:**
  - `page == "detail"`이면 `POST /internal/recommendations/detail`을 호출합니다. 이때 구매 위치 마커(`last_purchase_position`)를 조회해 함께 전달하며, `no_replay` 상태에서는 최근 30일 구매 상품(`CartAction`)을 `excluded_ids`에 추가합니다.
  - 그 외 화면(`home`, `list`)은 `POST /internal/recommendations`를 호출합니다.
  - 서명된 `list` 화면에서는 `X-Recommendation-Mode` 헤더가 없어도 `popular_only=true`로 요청합니다. 인기 목록을 요청한 정상 경로에서도 `status="fallback"`, `fallback_reason="screen_requested_popular"`가 반환됩니다. 시계 조회 시간이 초과되면 `redis_timeout`이 우선합니다.
  - 상품 목록을 열 때 `category`가 있으면 해당 값, 없으면 `department`를 화면 문맥의 `category_key`로 서명합니다(최대 255자). 이 키가 있으면 Django가 카탈로그 표시 정보를 채운 뒤 유한한 양수 가격과 분류 조건을 모두 만족하는 상품만 `items`와 `recommendations`에 남깁니다. 전체 인기 목록으로 보충한 상품도 같은 검사를 거치며, 일치하는 상품이 없으면 두 배열이 모두 비어 있습니다.
  - 분류는 `category_code`를 우선하고 없으면 `category_id`를 사용합니다. 대분류 키는 자신과 하위 분류를 포함하고 세부 분류 키는 정확히 일치해야 합니다. 예를 들어 `apparel.shoes.keds` 상품은 대분류 `apparel`에서 보이고 세부 분류 `apparel.shoes`에서는 제외됩니다. `other`는 분류 이름이 등록되지 않은 상품을 가리킵니다.
  - 내부 응답의 `screen_session_id`와 `screen_writer_run_id`는 제거합니다. 요청에 `raw_session_id`가 있고 내부 응답에 두 값이 모두 있을 때만 HMAC-SHA256 기반 `session_scope`를 추가합니다.
  - `raw_session_id`가 있는 웹 요청이면 `items`와 `recent_viewed_products`에 카탈로그 표시 정보(`label`, `category_display`, `category_icon`, `category_code`, `category_id`, `price`, `price_unit`)를 채워 반환합니다.
  - 화면 서버는 로그인 여부와 관계없이 유효한 브라우저 세션 값으로 `raw_session_id`를 구성합니다. 분석에 동의한 일반 계정만 내부 추천 요청에 `user_id`를 추가합니다. 비로그인·분석 미동의·동의 정보 누락·팀 시험 계정도 브라우저 세션 기준으로 개인화할 수 있습니다. 기존 배포본은 로그인 세션 만료·삭제 요청·계정 조회 실패로 실시간 추천을 허용할 수 없으면 홈에서 인기 목록만 요청합니다. #257 로컬 변경에서는 만료가 확인된 로그인 쿠키만 지우고 같은 브라우저 세션에서 로그인하지 않은 사용자로 개인화와 클릭을 계속합니다. 삭제 요청과 계정 조회 실패는 별도로 처리합니다.

#### 정상 처리 응답 (`HTTP 200`, 화면 API)

내부 API의 응답 필드를 기본으로 유지하되, 유효한 화면 문맥(`raw_session_id` 포함)이 있는 요청은 아래처럼 변환합니다. HTTP `200`은 개인화 성공만 뜻하지 않습니다. `status`·`is_fallback`·`fallback_reason`을 함께 확인하며, 상세 화면의 `unavailable`과 정상 빈 목록도 HTTP `200`으로 전달됩니다.

| 필드 | 화면 API 자료형 | 내부 응답과의 차이 |
|---|---|---|
| `request_id` | `string (uuid)` | 요청 추적 ID 유지 |
| `status` | `"ok" \| "fallback" \| "unavailable"` | 내부 처리 상태 유지 |
| `is_fallback` | `boolean` | 대체 처리 여부 유지 |
| `fallback_reason` | `string` (조건부) | 대체 추천·상세 `unavailable`의 사유 유지. 정상 응답에는 없을 수 있음 |
| `session_scope` | `string` (조건부) | 요청의 `raw_session_id`와 내부 응답의 `screen_session_id`·`screen_writer_run_id`가 모두 있을 때 추가. 조건 불충족 시 생략 |
| `recommendations` | `string[]` | 홈 인기 영역은 가격, 분류를 선택한 상품 목록은 가격과 분류를 검사한 뒤 남은 상품 ID 목록 |
| `recommendation_basis` | `string` (조건부) | 홈 개인화 응답은 `"personalized"`. 인기 목록·상세 추천에 이 값이 있다고 가정하지 않음 |
| `items` | `object[]` | `item_id`로 상품을 연결하고 순위와 표시 정보를 제공. 홈 개인화는 `reason`, `personalization_sources`, `related_product_ids`를 유지 |
| `recent_viewed_products` | `object[]` | 내부의 상품 ID 목록을 최근 조회 카드 목록으로 변환. 원본 앞 20개에서 중복 ID 제거 |
| `screen_session_id`, `screen_writer_run_id` | 반환하지 않음 | Django가 제거하는 내부 식별자 |

- **표시 정보:** `label`, `category_display`, `category_icon`, `category_code`, `category_id`, `price`(`number | null`), `price_unit`. 카탈로그를 조회할 수 없으면 내부 응답 메타데이터로 보완합니다.
- **최근 조회 카드:** 식별자는 `id`이며, 위 표시 정보 외에 `category`, `brand`, `brand_display`, `source_price`, `historical` 등을 포함합니다. 추천 카드의 `item_id`와 구분합니다.
- **빈 문맥 호출:** `raw_session_id`가 없으면 카드 변환과 `session_scope` 추가를 하지 않습니다. 이때 `recent_viewed_products`의 존재 여부·형식은 내부 응답을 따릅니다.

#### 홈에서 추천 이유를 표시하는 조건

홈 개인화 응답(`is_fallback=false`, `recommendation_basis="personalized"`)에서는 `recommendations` 순서대로 `items[].item_id`가 같은 상품을 찾습니다. 아래에서 처음 성립한 조건의 문구와 `reason`이 정확히 일치할 때만 해당 카드에 한 줄을 표시합니다. `personalization_sources` 배열의 순서는 우선순위에 영향을 주지 않습니다.

| 우선순위 | 상품별 근거 | 표시 문구 |
|---|---|---|
| 1 | `personalization_sources`에 `session_interest` 포함 | 이번 세션에서 관심을 보인 상품 |
| 2 | `personalization_sources`에 `prior_visit_interest` 포함 | 이전 세션에서 관심을 보인 상품 |
| 3 | `personalization_sources`에 `cf` 포함, `related_product_ids`에 유효한 기준 상품 ID가 하나 이상 있음 | 최근 관심 상품과 함께 관심받은 상품 |

- 근거가 유효해도 문구가 누락되거나 일치하지 않으면 상품만 표시합니다. 개인화 근거 자체가 없으면 해당 카드를 홈 개인화 줄에서 제외합니다.
- 인기 상품·최근 본 상품·상세 추천·대기 시간 초과로 복원한 직전 목록에는 이 문구를 붙이지 않습니다. 카드 그림은 기존 표시 정보로 화면에서 그릴 수 있으며 이미지 URL을 별도로 요청할 필요가 없습니다.
- 실제 화면에 처음 보인 추천 카드마다 노출을 기록합니다. 클릭은 같은 `impression_id`에 연결합니다. 추천 이유와 그림은 노출·클릭 전송 본문에 추가하지 않습니다. 최근 본 상품은 추천 노출·클릭 대상에서 제외합니다.

다음은 표시 정보가 채워진 정상 화면 응답의 **주요 필드 발췌 예시**입니다. 설명용 값이며, 모델·피처 버전 등 나머지 내부 응답 필드는 생략했습니다.

```json
{
  "request_id": "8e17b959-a57d-4d2a-9f11-5ec5327336eb",
  "status": "ok",
  "is_fallback": false,
  "recommendation_basis": "personalized",
  "session_scope": "b7f2c1a04d9e8f1234567890abcdef1234567890abcdef1234567890abcdef12",
  "recommendations": ["1004856"],
  "items": [
    {
      "item_id": "1004856",
      "rank": 1,
      "reason": "최근 관심 상품과 함께 관심받은 상품",
      "personalization_sources": ["cf"],
      "related_product_ids": ["1004767"],
      "brand": "samsung",
      "label": "samsung · 스마트폰",
      "category_display": "스마트폰",
      "category_icon": "category-icons/device-mobile.svg",
      "category_code": "electronics.smartphone",
      "category_id": "2053013555631882655",
      "price": 130.76,
      "price_unit": ""
    }
  ],
  "recent_viewed_products": [
    {
      "id": "1004767",
      "label": "xiaomi · 스마트폰",
      "category_display": "스마트폰",
      "category_icon": "category-icons/device-mobile.svg",
      "category_code": "electronics.smartphone",
      "category_id": "2053013555631882655",
      "price": 199.1,
      "price_unit": "",
      "historical": true
    }
  ]
}
```

#### 오류 응답 (`GET /api/recommendations/`)

| HTTP 상태 | 발생 조건 | 응답 본문 예시 |
|---|---|---|
| `400` | 체크포인트 오류 또는 잘못된 `X-Recommendation-Purpose` 값 | `{"request_id": "<uuid>", "detail": "행동 수신 확인 값을 확인해 주세요."}` |
| `403` | 문맥 서명 불일치·만료, `cart` 화면 호출, 홈 인기 조건 불일치 | `{"request_id": "<uuid>", "detail": "화면 세션을 확인해 주세요."}` |
| `502` | 내부 FastAPI가 HTTP `200` 이외 상태 반환(전체 추천 한도 초과로 인한 내부 `503` 포함) | `{"request_id": "<uuid>", "detail": "추천 API를 호출할 수 없습니다."}` |
| `503` | 내부 API 연결 실패, 타임아웃, 구매 체크포인트 또는 응답 불일치 | `{"request_id": "<uuid>", "detail": "추천 API를 호출할 수 없습니다."}` |

---

### 2.2 내부 API(홈·목록·재사용): `POST /internal/recommendations`

- **요청 헤더:** `Authorization: Bearer <token>` (필수), `X-Request-ID: <uuid>` (선택)
- **요청 본문 (`RecommendationInput`, 빈 본문 `{}` 허용, 추가 필드 허용)**

| 필드 | 자료형 | 기본값 | 설명 |
|---|---|---|---|
| `source` | `"web" \| "replay" \| "loadtest"` | `"web"` | 요청 출처 |
| `popular_only` | `boolean` | `false` | `true`면 인기 대체 추천 반환 |
| `request_purpose` | `"home_popular" \| null` | `null` | 홈 인기 영역 요청 표시 |
| `session_id` | `string \| null` | `null` | 필요 시 전달하는 세션 ID |
| `raw_session_id` | `string \| null` | `null` | `1..256`자 브라우저 원본 세션 키 |
| `user_id` | `string \| null` | `null` | 문자열이면 `1..256`자. `replay` 개인화에는 ASCII 숫자 문자열이 필요하며, 누락·비숫자 문자열은 개인화 판정에서 `no_session` 대체 추천 |
| `pending` | `boolean \| null` | `null` | 대기 행동 유무. `web`·`loadtest` 개인화는 `false`일 때만 진행하며, `true`·`null`·생략은 `action_pending` 대체 추천. `replay`는 `false`·`null`·생략 허용 |
| `last_action_position` | `object \| null` | `null` | 마지막 행동 Kafka 위치. `web`·`loadtest` 개인화 판정에서 누락·실행 ID/파티션/위치 불일치는 `action_not_applied` 대체 추천. `replay`는 생략 가능 |
| `page` | `string \| null` | `null` | 화면 구분(`home`, `list` 등) |
| `category_key` | `string \| null` | `null` | 상품 카테고리별 대체 인기 순위 키 |
| `current_product_id` | `integer \| null` | `null` | 현재 보고 있는 양의 정수 상품 ID |
| `excluded_ids` | `integer[]` | `[]` | 제외할 상품 ID 목록 |
| `limit` | `integer` | `10` | 반환 개수(`1..10`) |
| `replay_status` | `string \| null` | `null` | 재생 시계 상태 |
| `clock_failure_reason` | `"redis_timeout" \| null` | `null` | 시계 조회 타임아웃 전달 필드 |
| `replay_run_id` | `string \| null` | `null` | 재생 실행 ID (`no_replay`는 `null`) |
| `replay_at` | `string (UTC) \| null` | `null` | 타임존 포함 기준 시각 |

위의 개인화 조건은 요청 스키마의 필수 입력 조건과 다릅니다. **스키마 검증을 통과하고 해당 개인화 판정까지 도달했을 때**, 조건 불충족은 `422`가 아니라 HTTP `200`, `status: "fallback"`, `is_fallback: true`와 `fallback_reason`(`action_pending`, `action_not_applied`, `no_session`)으로 반환됩니다. 자료형·문자열 길이 등 스키마 위반은 여전히 `422`이며, 앞선 시계·모델·저장소 검증에서 다른 대체 사유가 먼저 결정될 수 있습니다.

`replay_at`은 `replay_clock_at`·`replay_time_utc` 별칭도 허용합니다. `request_purpose: "home_popular"`를 보낼 때는 `page == "home"`, `popular_only == true`, `source == "web"`, 비어 있지 않은 `raw_session_id`를 모두 만족해야 하며, 어긋나면 `422`(`Invalid home popularity context`)를 반환합니다.

```json
{
  "source": "web",
  "raw_session_id": "web-3f7a4b92-8e1a-4c2d-9f11-5ec5327336eb",
  "pending": false,
  "last_action_position": {
    "run_id": "rehearsal-20261209",
    "partition": 0,
    "offset": 42
  },
  "page": "home",
  "limit": 10,
  "replay_status": "replaying",
  "replay_run_id": "rehearsal-20261209",
  "replay_at": "2019-11-04T16:01:25+00:00"
}
```

#### 정상 응답 (`HTTP 200`, `status: "ok"`, `is_fallback: false`)

| 필드 | 자료형 | 설명 |
|---|---|---|
| `request_id` | `string (uuid)` | 요청 추적 ID |
| `status` | `"ok"` | 정상 개인화 상태 |
| `is_fallback` | `false` | 대체 추천 여부 |
| `rec_model_version` | `string` | 고정된 추천 모델 배포 버전 |
| `retriever_version` | `string` | 고정된 상품 관계 테이블 버전 |
| `ranker_version` | `string \| null` | 랭커 SHA-256(`keep_rules`는 `null`) |
| `ranking_mode` | `string` | 순위 계산 방식 |
| `recommendation_basis` | `string` | 추천 근거(`"personalized"` 또는 `"ranked"`) |
| `candidate_count` | `integer` | 투입된 후보 수(최대 100) |
| `feature_count` | `integer` | 모델 입력 피처 수(`18`) |
| `recommendations` | `string[]` | 추천 상품 ID 목록 |
| `items` | `object[]` | 추천 상품 상세 카드 목록 |
| `recent_viewed_products` | `string[]` | 최근 조회 상품 ID 목록(최대 20개) |
| `feature_revision` | `string` | 세션 피처 리비전 |
| `feature_as_of_at` | `string` | 배치 기준 시각 |
| `feature_read_at` | `string` | 피처 읽기 기준 시각 |
| `interest_day_revisions` | `object \| null` | 일별 관심 상품 리비전 맵 |
| `interest7d_as_of_at` | `string \| null` | 최근 7일 관심 배치 기준 시각 |
| `occurred_at` | `string` | 세션 마지막 행동 시각 |
| `session` | `object` | `{"as_of": str, "available_at": str}` |

- **상품별 필드**는 `item_id`, `rank`, `reason`, `personalization_sources`, `related_product_ids`, `brand`, `category`, `price`입니다. 개인화 추천은 2.1절의 세 가지 이유를 사용합니다. 일반 순위(`ranked`)에서는 "최근 구매 인기 상품"과 "추천 정보가 부족해 상품 목록에서 보충"도 반환할 수 있습니다.
- **개인화 선별**은 `source="web"`이고 `raw_session_id`가 있는 홈 또는 내부 API의 목록 개인화 요청에 적용합니다. 2.1절의 근거가 있는 상품 중 재생 시각까지 가장 최근에 관측한 가격이 유한한 양수인 상품만 남깁니다. 가격이 0이거나 없으면 과거 가격을 대신 쓰지 않습니다. 기존 순서대로 뒤 후보에서 채워 요청 한도 내 최대 10개를 반환하고 순위를 1부터 다시 매깁니다. `candidate_count`는 가격 필터 적용 전 모델 입력 후보 수입니다.
- **정상 빈 목록**은 근거 또는 가격 조건을 충족하는 상품이 하나도 없는 경우입니다. `status="ok"`, `is_fallback=false`, `recommendation_basis="personalized"`, `recommendations=[]`, `items=[]`를 반환합니다. 홈 인기 줄은 독립적으로 유지합니다. 서명된 목록 화면은 2.1절에 따라 항상 인기 목록을 요청합니다.
- **조건부 응답 필드:** 비재생 `raw_session_id` 요청에는 내부용 `screen_session_id`·`screen_writer_run_id`가 포함되며(Django가 제거 후 `session_scope`로 변환), `source == "replay"`에는 `session_id`·`feature_record`가 포함됩니다.
- **순위 선택 파일 검증 규칙:** 모델 묶음 안의 `serving-selection.json`을 우선 읽고, 고정된 배포 버전 및 같은 묶음의 `ranking-comparison.json` 체크섬을 대조합니다. 이 파일이 없는 예전 모델에 한해서만 `REC_RANKING_SELECTION_FILE`·`REC_RANKING_SELECTION_SHA256` 호환 경로를 사용하며, 고정된 모델 버전이 `REC_LEGACY_SELECTION_MODEL_VERSION`과 일치해야 합니다. 묶음 안의 선택 파일이 잘못됐으면 환경 변수 경로로 우회하지 않고 로드를 거부합니다. 따라서 환경 변수만 바꿔 묶음에 포함된 순위 선택을 덮어쓸 수 없습니다. 검증된 선택에 따라 `keep_rules`(`ranking_mode: "cart_recent_purchase_popularity"`, `ranker_version: null`) 또는 `recommend_hybrid`(`ranking_mode: "protected_interest_then_lightgbm"`)로 응답합니다. 파일 누락·체크섬/모델/정책/상품 관계 테이블 불일치 시 새 묶음 로드를 거부하고, 초기 기동 실패 시 `bundle_unavailable` 대체 추천과 모델 버전 조회 `503`을 반환합니다(갱신 중 실패 시 직전 검증 묶음 유지).

```json
{
  "request_id": "8e17b959-a57d-4d2a-9f11-5ec5327336eb",
  "status": "ok",
  "is_fallback": false,
  "rec_model_version": "rec-2026.12.01-1",
  "retriever_version": "cf-b1856bfc664063fb2ea4",
  "ranker_version": "6595e06b00000000000000000000000000000000000000000000000000000000",
  "ranking_mode": "protected_interest_then_lightgbm",
  "recommendation_basis": "personalized",
  "candidate_count": 100,
  "feature_count": 18,
  "recommendations": ["1005115", "1004856"],
  "items": [
    {
      "item_id": "1005115",
      "rank": 1,
      "reason": "이번 세션에서 관심을 보인 상품",
      "personalization_sources": ["session_interest"],
      "related_product_ids": [],
      "brand": "apple",
      "category": "electronics.smartphone",
      "price": 916.25
    },
    {
      "item_id": "1004856",
      "rank": 2,
      "reason": "최근 관심 상품과 함께 관심받은 상품",
      "personalization_sources": ["cf"],
      "related_product_ids": ["1004767"],
      "brand": "samsung",
      "category": "electronics.smartphone",
      "price": 130.76
    }
  ],
  "recent_viewed_products": ["1004767"],
  "feature_revision": "rehearsal-20261209:0:42",
  "feature_as_of_at": "2019-11-04T00:00:00Z",
  "feature_read_at": "2019-11-04T16:01:25+00:00",
  "interest_day_revisions": {"2019-11-04": 42},
  "interest7d_as_of_at": "2019-11-04T00:00:00Z",
  "occurred_at": "2019-11-04T16:01:20+00:00",
  "session": {
    "as_of": "2019-11-04T16:01:20+00:00",
    "available_at": "2019-11-04T16:01:21+00:00"
  },
  "screen_session_id": "web:11111111-2222-4333-8444-555555555555",
  "screen_writer_run_id": "rehearsal-20261209"
}
```

#### 대체 추천 응답 (`HTTP 200`, `status: "fallback"`, `is_fallback: true`)

인기 목록을 명시적으로 요청했거나 저장소 장애·미준비·시간 초과가 발생한 경우, 또는 개인화 한도에 도달한 경우에는 HTTP `200`으로 대체 인기 목록을 반환합니다. 장애를 집계할 때는 `fallback_reason`으로 인기 목록 요청(`screen_requested_popular`)을 구분합니다.

```json
{
  "request_id": "4f87a336-0000-4000-8000-000000000001",
  "status": "fallback",
  "is_fallback": true,
  "fallback_reason": "redis_not_ready",
  "rec_model_version": "pop-20191101T000000Z-r1",
  "feature_as_of_at": "2019-11-01T00:00:00Z",
  "feature_read_at": null,
  "interest_day_revisions": null,
  "interest7d_as_of_at": null,
  "recommendations": ["1004856", "1004767"],
  "items": [
    {
      "product_id": "1004856",
      "rank": 1,
      "buyer_count": 1240,
      "category_id": "2053013555631882655",
      "category_code": "electronics.smartphone",
      "brand": "samsung",
      "price": 130.76
    },
    {
      "product_id": "1004767",
      "rank": 2,
      "buyer_count": 980,
      "category_id": "2053013555631882655",
      "category_code": "electronics.smartphone",
      "brand": "xiaomi",
      "price": 199.10
    }
  ]
}
```

#### 오류 응답 (`POST /internal/recommendations`)

| HTTP 상태 | 발생 조건 | 응답 본문 |
|---|---|---|
| `401` | Bearer 토큰 누락 또는 불일치 | `{"detail": "Internal service authentication required"}` |
| `422` | `X-Request-ID` 형식 오류, 스키마 오류, `home_popular` 문맥 위반 | `{"detail": "..."}` |
| `499` | 처리 중 클라이언트 연결 단절 | 빈 본문 |
| `503` | 전체 추천 동시 처리 한도 도달(응답 헤더 `Retry-After: 1`) | `{"detail": "Recommendation capacity exceeded"}` |

---

### 2.3 내부 API(상세 "함께 본 상품"): `POST /internal/recommendations/detail`

상품 상세 화면에서 "다른 고객이 함께 본 상품"을 반환합니다. 세션 행동이 Redis에 반영될 때까지 기다리지 않고, 현재 상품(`current_product_id`)의 상품 관계 테이블(`rec.item_neighbor`) 이웃만 조회합니다.

- **요청 헤더:** `Authorization: Bearer <token>` (필수), `X-Request-ID: <uuid>` (선택)
- **요청 본문 (`DetailRecommendationInput`, 빈 본문 불가)**

| 필드 | 자료형 | 필수 | 설명 |
|---|---|---|---|
| `source` | `"web"` | 선택(기본 `"web"`) | 웹 요청만 허용 |
| `page` | `"detail"` | 필수 | 상세 화면 고정 |
| `current_product_id` | `integer` (`1..2^63-1`) | 필수 | 기준 상품 ID |
| `raw_session_id` | `string` (`^web-<uuid4>$`) | 필수 | 브라우저 원본 세션 키 |
| `last_purchase_position` | `object \| null` | 선택(기본 `null`) | 마지막 구매 Kafka 위치 |
| `user_id` | `string \| null` | 선택(기본 `null`) | 화면 요청은 2.1절의 계정 식별 조건 적용 |
| `excluded_ids` | `integer[]` | 선택(기본 `[]`) | 추가 제외 상품 ID 목록 |
| `limit` | `integer` (`1..10`) | 선택(기본 `10`) | 반환 개수 |
| `replay_status` | `string \| null` | 선택 | 재생 시계 상태 |
| `replay_run_id` | `string \| null` | 선택 | 재생 실행 ID |
| `replay_at` | `string (UTC) \| null` | 선택 | 기준 시각 |

```json
{
  "source": "web",
  "page": "detail",
  "current_product_id": 1004767,
  "raw_session_id": "web-3f7a4b92-8e1a-4c2d-9f11-5ec5327336eb",
  "last_purchase_position": null,
  "limit": 10,
  "replay_status": "replaying",
  "replay_run_id": "rehearsal-20261209",
  "replay_at": "2019-11-04T16:01:25+00:00"
}
```

- **정상 응답 (`HTTP 200`, `status: "ok"`, `is_fallback: false`):**
  - `ranking_mode`는 `"item_neighbors"`, `feature_revision`·`feature_as_of_at`·`interest_day_revisions`·`interest7d_as_of_at`는 `null`, `feature_read_at`은 `replay_at`입니다.
  - `items[]`에는 `item_id`, `category_code`, `category_id`, `category`, `brand`, `price`, `rank`, `score`(관계 유사도)가 담깁니다.
  - 30일 이내 브라우저·사용자 구매 이력, `excluded_ids`, 현재 상품(`current_product_id`)은 제외하고, SQL 실행 중 새 구매가 생겼는지 응답 직전 한 번 더 확인합니다.
  - 재생 시각까지 최신 가격이 유한한 양수인 이웃만 남겨 관계 순서대로 `limit`개까지 채웁니다(최대 10개). 조건을 통과한 이웃이 부족하면 그 수만 반환합니다. 이웃은 있지만 모두 제외되면 `status="ok"`, `is_fallback=false`와 빈 목록을 반환합니다.

- **상세 전용 대체·장애 규칙:**
  - **이웃 없음 (`detail_no_neighbors`):** 상품 관계 테이블에 이웃이 없을 때만 `status: "fallback"`, `is_fallback: true`로 대체 인기 목록을 반환합니다(구매 이력·`excluded_ids`·현재 상품 제외는 유지).
  - **요청 수락 후 그 밖의 대체 사유:** 모델 묶음 미로드(`bundle_unavailable`), Redis 미준비(`redis_not_ready`), 입력/조회 오류(`detail_inputs_unavailable`, `feature_store_unavailable`, `anchor_product_unavailable`), 타임아웃 등에서는 **인기 목록으로 대체하지 않고** HTTP `200`에 `status: "unavailable"`, `is_fallback: true`, `recommendations: []`, `items: []`를 반환하며, **`fallback_reason`에도 해당 장애·실패 사유를 포함**합니다. 상세 화면의 대체 사유를 집계할 때는 `status == "fallback"`만 고르지 말고 `unavailable` 응답의 `fallback_reason`도 포함해야 합니다.

- **오류 응답 (`POST /internal/recommendations/detail`):** `401`(인증 실패), `422`(`Invalid X-Request-ID`, `Invalid recommendation request`, 빈 본문 시 `Detail product context required`), `499`(클라이언트 연결 단절), `503`(전체 추천 동시 처리 한도 도달, `Retry-After: 1`).

---

### 2.4 보조 조회: `GET /internal/model-version/{name}`

현재 FastAPI 워커 프로세스 메모리에 실제로 로드된 모델 스냅샷만 반환합니다.

- **인증:** `Authorization: Bearer <token>` 필수, `Cache-Control: no-store` 반환.
- **`name = "rec_model"`:** `200` `{"rec_model_version": "<버전>", "bundle_sha256": "<64자리 sha256>"}` / 미로드(순위 선택 파일 거부 포함) 시 `503` (`"Recommendation model is not loaded"`).
- **`name = "conversion_model"`:** `200` `{"conversion_model_version": "<버전>", "model_sha256": "<64자리 sha256>", "bundle_sha256": "<64자리 sha256 | null>"}` / 미로드 시 `503` (`"Conversion model is not loaded"`).
- **그 외 `name`:** `404` (`"Unknown model"`), 인증 실패 `401`, `X-Request-ID` 오류 `422`.

---

## 3. 구매 전환 예측 API (`POST /internal/conversion-predictions`)

예측 요청 처리 작업(`conversion_request_worker.py`)이 Kafka `rec_conversion_request` 토픽 메시지를 읽어 내부 토큰으로 호출합니다. 온라인 스토어(Redis)를 읽지 않고 요청에 실린 입력으로 확률을 계산해 PostgreSQL(`conversion.prediction`)에 저장합니다.

### 3.1 요청 헤더 및 본문

- **헤더:** `Authorization: Bearer <token>` (필수), `X-Request-ID: <uuid>` (선택)
- **스키마 버전 호환:** `schema_version`은 **필수이며 기본값이 없습니다**. 현재 형식은 `"2"`이고, 필드를 생략하면 `422`로 거절합니다. `"1"`은 시각 필드 4종(`event_time_utc`→`occurred_at`, `replay_time_utc`→`replay_clock_at`, `input_time_utc`→`input_occurred_at`, `produced_at_utc`→`produced_at`)을 자동 변환하며, v1·v2 필드를 섞어 보내면 `422`로 거절합니다.

| 구분 | 필드 | 자료형 / 제약 | 설명 |
|---|---|---|---|
| 봉투(필수) | `schema_version` | `"2"` (또는 `"1"`) | 기본값 없음. 생략 시 `422` |
| 봉투(필수) | `source` | `"web" \| "loadtest" \| "replay" \| "test"` | 요청 출처 |
| 봉투(필수) | `replay_run_id` | `string \| null` | `replay` 출처는 비공백 필수 |
| 봉투(필수) | `user_id` | `string \| null` | 사용자 ID |
| 봉투(필수) | `raw_session_id` | `string \| null` | `web`·`loadtest`는 비공백 필수 |
| 봉투(필수) | `session_id` | `string` | 세션 ID |
| 봉투(필수) | `event_id` | `string` | 행동 이벤트 ID |
| 봉투(필수) | `sequence` | `integer` (`0..2^63-1`) | 행동 순번(`web`은 `1` 이상) |
| 봉투(필수) | `event_type` | `"view" \| "cart"` | 예측 대상 행동 유형 |
| 봉투(필수) | `occurred_at`, `replay_clock_at`, `produced_at` | `string (UTC ms)` | UTC 밀리초 정밀도 타임스탬프 |
| 입력(검증) | `input_event_id`, `input_occurred_at` | `string` / `UTC ms` | `event_id`·`occurred_at`과 일치해야 정상 |
| 입력(검증) | `input_version` | `string` | `"sequence-input-v1"`과 일치해야 정상 |
| 입력(검증) | `feature_revision` | `string` | 비공백 문자열 |
| 입력(검증) | `inputs` | `object` | 6개 시퀀스 피처 객체 |

- **`inputs` 6개 키:** `sequence_actions`(1~5 정수), `same_product_view_run`(0~`sequence_actions` 정수), `product_switch_rate`(0~1 실수), `returned_to_product`(0 또는 1), `last_pair`(`"start"`, `<view|cart>_<view|cart>_<same|other>`, `"unknown"`), `product_pattern`(`"A"`, `"AA"`, `"AB"`, `"AAA"`, `"AAB"`, `"ABA"`, `"ABB"`, `"ABC"`, `"unknown"`).
- **출처별 식별자 규칙(불일치 시 `422`):** `web`은 `sequence >= 1`, `event_id`/`session_id`=`web:<uuid>`, `raw_session_id`=`web-<uuid>`, `user_id`=`null` 또는 `web-<숫자>`여야 합니다. `loadtest`는 `load:<tag>:<seq>`·`load-<tag>-<숫자>`·`load-<tag>`, `replay`는 `<prefix>:<sequence>`·숫자 `user_id` 형식을 따릅니다.

```json
{
  "schema_version": "2",
  "source": "web",
  "replay_run_id": "rehearsal-20261209",
  "user_id": null,
  "raw_session_id": "web-3f7a4b92-8e1a-4c2d-9f11-5ec5327336eb",
  "session_id": "web:11111111-2222-4333-8444-555555555555",
  "event_id": "web:22222222-3333-4444-8555-666666666666",
  "sequence": 2,
  "event_type": "view",
  "occurred_at": "2019-11-04T16:01:20.000Z",
  "replay_clock_at": "2019-11-04T16:01:25.000Z",
  "produced_at": "2019-11-04T16:01:25.120Z",
  "input_event_id": "web:22222222-3333-4444-8555-666666666666",
  "input_occurred_at": "2019-11-04T16:01:20.000Z",
  "input_version": "sequence-input-v1",
  "feature_revision": "rehearsal-20261209:0:42",
  "inputs": {
    "sequence_actions": 2,
    "same_product_view_run": 1,
    "product_switch_rate": 1.0,
    "returned_to_product": 0,
    "last_pair": "view_view_other",
    "product_pattern": "AB"
  }
}
```

### 3.2 응답 형식 (`HTTP 200`)

- **응답 헤더:** `X-Request-ID`(UUID)와 `X-Conversion-Input-Conflict`(`"true"` | `"false"`)를 반환합니다. 동일 `(source, replay_run_id, event_id)` 재전송 시 기존 행의 `inputs`, `input_version`, `feature_revision`, `user_id`, `session_id`, `occurred_at` 중 하나라도 다르면 `"true"`입니다.

| 필드 | 자료형 | 설명 |
|---|---|---|
| `prediction_id` | `string (uuid)` | 예측 고유 식별자 |
| `status` | `"ok" \| "invalid_input"` | 예측 또는 입력 오류 저장 결과 |
| `reason` | `string \| null` | `ok`면 `null`, 오류면 사유 5종 |
| `purchase_probability` | `number \| null` | 구매 전환 확률 (`0.0 ~ 1.0`) |
| `coupon_eligible` | `boolean` | `0.10 <= p < 0.30`이면 `true` |
| `conversion_model_version` | `string` | 모델 배포 버전 |
| `input_version` | `string` | 입력 계약 버전(`"sequence-input-v1"`) |
| `feature_revision` | `string \| null` | 피처 리비전 |
| `model_format` | `string` | 모델 포맷(`"sequence-logistic-v1"` 등) |
| `model_artifact_sha256` | `string` | 모델 아티팩트 SHA-256 |
| `model_bundle_sha256` | `string \| null` | `purchase.json` 묶음 SHA-256 |
| `coupon_rule_version` | `"coupon-v1"` | 쿠폰 판정 규칙 버전 |
| `label_version` | `"purchase-label-v3"` | 학습 라벨 버전 |

- **`invalid_input` 5종(HTTP `200` 저장·반환, `purchase_probability: null`, `coupon_eligible: false`):**

| `reason` | 발생 조건 |
|---|---|
| `input_event_mismatch` | `input_event_id != event_id` 또는 `input_occurred_at != occurred_at` |
| `invalid_input_version` | `input_version != model.input_version` |
| `invalid_feature_revision` | `feature_revision` 누락·공백·NUL 문자 |
| `invalid_input_fields` | `inputs`가 딕셔너리가 아니거나 6개 키 집합과 불일치 |
| `invalid_sequence_features` | 6개 피처 값 범위 또는 행동 순서 일관성 위반 |

```json
{
  "prediction_id": "2c9d8f40-3f7a-4b92-8e1a-1234567890ab",
  "status": "ok",
  "reason": null,
  "purchase_probability": 0.1842,
  "coupon_eligible": true,
  "conversion_model_version": "conversion-2026.12.02-1",
  "input_version": "sequence-input-v1",
  "feature_revision": "rehearsal-20261209:0:42",
  "model_format": "sequence-logistic-v1",
  "model_artifact_sha256": "1c197410ff4f945daed603f4ab6e63a8ab625f31addcfcfc356df29425284d9b",
  "model_bundle_sha256": "e6d348dc36da8ee6cadac998034378025c4f2efc5ee816fc6dd36220bc9aacc3",
  "coupon_rule_version": "coupon-v1",
  "label_version": "purchase-label-v3"
}
```

```json
{
  "prediction_id": "9a10b2c3-4d5e-4f60-8123-abcdef012345",
  "status": "invalid_input",
  "reason": "invalid_sequence_features",
  "purchase_probability": null,
  "coupon_eligible": false,
  "conversion_model_version": "conversion-2026.12.02-1",
  "input_version": "sequence-input-v1",
  "feature_revision": "rehearsal-20261209:0:42",
  "model_format": "sequence-logistic-v1",
  "model_artifact_sha256": "1c197410ff4f945daed603f4ab6e63a8ab625f31addcfcfc356df29425284d9b",
  "model_bundle_sha256": "e6d348dc36da8ee6cadac998034378025c4f2efc5ee816fc6dd36220bc9aacc3",
  "coupon_rule_version": "coupon-v1",
  "label_version": "purchase-label-v3"
}
```

### 3.3 멱등 저장·쿠폰 선점·피드백 발행 및 오류 응답

- **중복 방지:** `(source, replay_run_id, event_id)` 유니크 제약으로 재전송 시 모델을 재실행하지 않고 최초 저장 결과를 반환합니다.
- **세션당 쿠폰 1회 선점:** `coupon_eligible=true`이면 서브트랜잭션으로 `coupon_claimed_at`을 기록하고 `coupon_shown = NULL`로 둡니다. 이미 다른 예측이 선점했다면 쿠폰 선점만 롤백하고 예측 행은 유지합니다.
- **피드백 발행 및 복구:** `source != "test"`이고 `published_at IS NULL`이면 `rec_feedback` 토픽(`acks=all`) 발행 확인 후 `published_at`을 기록합니다. 발행 실패 시 `503`을 반환하되 DB 행은 유지하며, 복구 루프(5초 이상 경과 행, 회당 최대 20건, 1초 간격, `FOR UPDATE SKIP LOCKED`)가 원래 `prediction_id`로 재발행합니다.

| HTTP 상태 | 발생 조건 | 응답 본문 |
|---|---|---|
| `401` | Bearer 토큰 누락 또는 불일치 | `{"detail": "Internal service authentication required"}` |
| `422` | `X-Request-ID` 오류, 봉투/버전 혼용, 출처별 식별자 위반 | `{"detail": "..."}` |
| `503` | DB 풀 없음, 모델 미로드, 발행기 오류, DB·시간 초과 | `{"detail": "..."}` |

예측 요청 처리 작업(`conversion_request_worker.py`)은 HTTP `422` 중 `detail`이 `Invalid prediction request envelope` 또는 `Invalid prediction source identifiers`인 요청만 실패 토픽(`rec_conversion_request_failed`)으로 격리합니다. 실패 토픽 발행 확인을 받은 뒤 해당 메시지를 처리 완료로 표시합니다. 그 밖의 `422`, `503`, 일시 장애와 호환되지 않는 응답은 원본 요청 본문을 유지해 재시도합니다. HTTP `200`도 `status`가 `ok` 또는 `invalid_input`이고 0이 아닌 유효한 예측 UUID와 `X-Conversion-Input-Conflict` 헤더(`true` 또는 `false`)가 있어야 저장 성공으로 처리합니다.

---

## 4. 반영 확인 API

브라우저가 화면을 열기 전까지 보낸 마지막 행동이 Kafka를 거쳐 Redis 온라인 스토어에 반영됐는지 폴링으로 확인합니다.

### 4.1 화면 API: `GET /api/screen/reflection/`

- **허용 화면:** `home`, `list`, `cart`, `detail`
- **요청 쿠키·헤더:** `deskroom_session`, `web_session_id`, `X-Recommendation-Context`, `X-Action-Checkpoint`
- **클라이언트 폴링:** 간격 `300ms`(`REFLECTION_POLL_INTERVAL_MS`), 최대 대기 `10000ms`(`REFLECTION_TIMEOUT_MS`)
- **화면별 동작 차이:**
  - `home` 화면은 진입 즉시 `X-Recommendation-Mode: popular`와 `X-Recommendation-Purpose: home_popular`를 지정해 인기 목록을 별도로 요청합니다. 반영 확인이 `applied`일 때만 개인화 추천을 추가로 요청합니다. 대기 시간 초과 시 같은 세션 범위의 직전 개인화 목록이 있으면 복원합니다. 쿠폰은 5.1절의 조건을 따릅니다.
  - `list` 화면은 **진입 시 반영 확인과 관계없이 바로 인기 목록(`X-Recommendation-Mode: popular`)을 요청**합니다. 반영 확인은 `applied`일 때 쿠폰 조회 여부를 정할 때만 사용하며, 그 결과(시간 초과, `no_session`, `applied`, `unavailable`)에 따라 추천을 다시 요청하지 않습니다.
  - `cart` 화면은 반영 확인 결과가 `applied`이고 쿠폰 조회 토큰이 있을 때만 쿠폰을 조회합니다. 추천 영역은 없습니다.
  - `detail` 화면은 **반영 확인을 기다리지 않고 바로 추천(`GET /api/recommendations/`)을 요청**하며, 쿠폰은 조회하지 않습니다. `GET /api/screen/reflection/`을 직접 호출할 때도 `page == "detail"`이면 구매 위치 마커 확인을 생략하고 `coupon_token`을 항상 `null`로 반환합니다.
  - 실시간 추천이 제한되거나 시계·구매 위치 마커·내부 API 통신에 문제가 있으면 Django는 HTTP `200`에 `status: "unavailable"`을 반환합니다. `session_scope`와 `coupon_token`은 모두 `null`입니다.

| 응답 필드 | 자료형 | 설명 |
|---|---|---|
| `status` | `"pending" \| "applied" \| "no_session" \| "unavailable"` | 반영 상태 |
| `session_scope` | `string \| null` | HMAC-SHA256 세션 범위 해시 |
| `coupon_token` | `string \| null` | 서명된 쿠폰 조회 확인 토큰 |

`coupon_token`은 `page != "detail"`, `status == "applied"`, `can_check_coupon == true`이고 내부 응답에 `session_id`와 `writer_run_id`가 모두 있을 때 발급되며 유효기간은 `max(1, REFLECTION_TIMEOUT_MS / 1000)`초(기본 10초)입니다.

```json
{
  "status": "applied",
  "session_scope": "b7f2c1a04d9e8f1234567890abcdef1234567890abcdef1234567890abcdef12",
  "coupon_token": "W3JlaGVhcnNhbC0yMDI2MTIwOSIsIndyaXRlci0xIiwid2ViOjEyMzQiXQ:1t..."
}
```

- **오류 응답:** `400` (`{"error": "행동 수신 확인 값을 확인해 주세요."}`), `403` (`{"error": "화면 세션을 확인해 주세요."}`)

### 4.2 내부 API: `POST /internal/screen/reflection`

- **요청 헤더:** `Authorization: Bearer <token>` (필수), `X-Request-ID: <uuid>` (선택)
- **요청 본문 (`ScreenQuery`, 추가 필드 금지)**

| 필드 | 자료형 / 제약 | 필수 | 설명 |
|---|---|---|---|
| `raw_session_id` | `string` (`^web-<uuid4>$`) | 필수 | 브라우저 원본 세션 키 |
| `pending` | `boolean` | 필수 | 대기 행동 유무 |
| `last_action_position` | `object \| null` | 필수(값 `null` 가능) | 마지막 행동 Kafka 위치 |
| `last_purchase_position` | `object \| null` | 선택(기본 `null`) | 마지막 구매 Kafka 위치 |
| `replay_status` | `"no_replay" \| "replaying" \| "operator_paused"` | 필수 | 재생 상태 |
| `replay_run_id` | `string \| null` (최대 255자) | 필수(값 `null` 가능) | 재생 실행 ID |
| `replay_at` | `string (AwareDatetime)` | 필수 | 기준 시각 |

`no_replay`일 때는 `replay_run_id`가 `null`이어야 하고, `replaying`·`operator_paused`일 때는 비공백 문자열이어야 합니다.

```json
{
  "raw_session_id": "web-3f7a4b92-8e1a-4c2d-9f11-5ec5327336eb",
  "pending": false,
  "last_action_position": {
    "run_id": "rehearsal-20261209",
    "partition": 0,
    "offset": 42
  },
  "last_purchase_position": null,
  "replay_status": "replaying",
  "replay_run_id": "rehearsal-20261209",
  "replay_at": "2019-11-04T16:01:25+00:00"
}
```

#### 상태 4종 및 `can_check_coupon` 판정 규칙

| `status` | 판정 조건 |
|---|---|
| `no_session` | 행동 위치가 없고 `pending=false`인 경우. 또는 요청한 위치까지 반영됐지만 세션 ID가 없거나 마지막 통과 행동 후 30분을 넘긴 경우 |
| `pending` | 세션 기록 없음(`reason: "session_missing"`), 행동 위치의 실행 ID·파티션 불일치, 처리 위치 미도달. 반영 전에는 세션 ID가 없거나 30분을 넘겨도 대기 |
| `applied` | 행동·구매 위치 모두 반영 완료 및 `rec:redis:recovered` 확인 |
| `unavailable` | 상태와 실행 ID의 모순, 구매 위치의 실행 ID 불일치, 시간 역전(`age < 0`), Redis 미준비·시간 초과 |

`can_check_coupon`은 `status == "applied"`이고 현재 세션 해시의 `session_id`·`processed_position`·`purchased`를 다시 읽어 `purchased == "0"`이 명시적으로 확인된 경우에만 `true`입니다. 현재 세션 기록이 아직 없으면 `status: "pending"`과 함께 `"reason": "session_missing"`을 반환해 세션 만료(`no_session`)와 구분합니다.

- **응답 (`HTTP 200`):** `{"request_id": "<uuid>", "status": "applied", "session_id": "web:...", "writer_run_id": "...", "can_check_coupon": true}` (세션 기록 없음 시 `"status": "pending", "reason": "session_missing"` 포함)
- **오류 응답:** `401` (`Internal service authentication required`), `422` (`Invalid X-Request-ID` 또는 `ScreenQuery` 검증 실패)

---

## 5. 쿠폰 조회 API

반영 확인에서 `can_check_coupon=true`로 확인된 미구매 세션에 선점된 쿠폰이 있으면 최대 1회 노출로 확정하고 `prediction_id`를 반환합니다.

### 5.1 화면 API: `POST /api/screen/coupon/`

- **허용 화면:** `home`, `list`, `cart` (`detail` 화면 호출 시 `403` 거부)
- **화면별 호출 시점**은 4.1절을 따릅니다. 홈과 상품 목록은 화면에 진입하면 인기 목록을 즉시 요청합니다. 반영 확인 결과가 `applied`이면 홈만 개인화 추천을 추가 요청하며, 상품 목록은 인기 목록을 유지합니다. 홈·상품 목록·장바구니는 반영 확인에서 쿠폰 조회 토큰을 받았을 때만 쿠폰을 조회합니다. 상품 상세는 쿠폰을 조회하지 않습니다.
- **요청 쿠키·헤더:** `deskroom_session`, `web_session_id`, `X-CSRFToken`, `X-Recommendation-Context`, `X-Action-Checkpoint`, `X-Coupon-Context`(`coupon_token`, 최대 4096자)
- **쿠폰 조회 토큰은** 서명된 화면 문맥, 분석용 사용자 ID(없으면 `null`), 마지막 행동 위치와 연결됩니다. 유효 시간은 `max(1, REFLECTION_TIMEOUT_MS / 1000)`초로 기본 10초입니다. 만료되거나 다른 문맥에 사용하면 `403`을 반환합니다.
- **CSRF 갱신:** CSRF 검증 실패 시 `403`(`{"error": "...", "code": "csrf_rejected"}`)을 반환하며, 브라우저는 `GET /api/screen/csrf/`에 `X-Web-Session: web-<web_session_id>` 헤더를 실어 CSRF 쿠키를 1회 갱신 후 재시도합니다.
- **응답 (`HTTP 200`):** 쿠폰을 확정하면 `{"prediction_id": "<uuid>"}`를 반환합니다. 대상이 없거나 행동이 대기 중인 경우, 재생 실행 ID가 바뀐 경우, 시계·구매 위치 마커·내부 API 확인에 실패한 경우에는 `{"prediction_id": null}`을 반환합니다. 브라우저는 ID가 있을 때만 쿠폰을 안내합니다.
- **오류 응답:** `400` (`{"error": "행동 수신 확인 값을 확인해 주세요."}`), `403` (실시간 추천 제한 시 `{"error": "쿠폰을 확인할 수 없습니다."}`, 화면 문맥·토큰 오류 시 `{"error": "쿠폰 조회를 위한 화면 반영 확인이 필요합니다."}`, CSRF 실패 시 `code: "csrf_rejected"`)

### 5.2 내부 API: `POST /internal/screen/coupon`

- **요청 헤더:** `Authorization: Bearer <token>` (필수), `X-Request-ID: <uuid>` (선택)
- **요청 본문 (`CouponQuery`, 추가 필드 금지)**

| 필드 | 자료형 / 제약 | 필수 | 설명 |
|---|---|---|---|
| `raw_session_id` | `string` (`^web-<uuid4>$`) | 필수 | 브라우저 원본 세션 키 |
| `pending` | `boolean` | 필수 | 대기 행동 유무 |
| `last_action_position` | `object \| null` | 필수(값 `null` 가능) | 마지막 행동 Kafka 위치 |
| `last_purchase_position` | `object \| null` | 선택(기본 `null`) | 마지막 구매 Kafka 위치 |
| `replay_status` | `"no_replay" \| "replaying" \| "operator_paused"` | 필수 | 재생 상태 |
| `replay_run_id` | `string \| null` (최대 255자) | 필수(값 `null` 가능) | 재생 실행 ID |
| `replay_at` | `string (AwareDatetime)` | 필수 | 기준 시각 |
| `expected_session_id` | `string` (`1..255`자) | 필수 | 검증할 기대 세션 ID |
| `expected_writer_run_id` | `string` (`1..255`자) | 필수 | 검증할 기대 기록기 실행 ID |

```json
{
  "raw_session_id": "web-3f7a4b92-8e1a-4c2d-9f11-5ec5327336eb",
  "pending": false,
  "last_action_position": {
    "run_id": "rehearsal-20261209",
    "partition": 0,
    "offset": 42
  },
  "last_purchase_position": null,
  "replay_status": "replaying",
  "replay_run_id": "rehearsal-20261209",
  "replay_at": "2019-11-04T16:01:25+00:00",
  "expected_session_id": "web:11111111-2222-4333-8444-555555555555",
  "expected_writer_run_id": "rehearsal-20261209"
}
```

- **확정 절차 및 동시성/단절 방어:**
  1. 진입 시 연결 끊김 여부를 확인하고 Redis 상태(`applied`, `can_check_coupon=true`, 기대 세션·실행 ID, `redis_run_id`)를 검증합니다.
  2. PostgreSQL 트랜잭션 안에서 Redis 상태를 다시 확인합니다. `source="web"`이며 재생 실행 ID와 세션 ID가 일치하고, `raw_session_id`가 `NULL`이거나 요청과 같은 예측 중 `occurred_at <= replay_at`이고 `coupon_claimed_at IS NOT NULL AND coupon_shown IS NULL`인 건의 `coupon_shown`을 `TRUE`로 바꾸고 `coupon_shown_at`을 기록합니다.
  3. 커밋 직전에 Redis 상태와 클라이언트 연결 상태를 한 번 더 확인하며, 변경 또는 단절 시 트랜잭션을 롤백합니다.

```json
{
  "request_id": "7b8c9d0e-1111-4222-8333-444455556666",
  "prediction_id": "2c9d8f40-3f7a-4b92-8e1a-1234567890ab"
}
```

조회 대상이 없거나 최초 확인에서 세션·기록 작업 실행 ID가 기대값과 다르면 `prediction_id=null`을 반환합니다. Redis 상태를 확인할 수 없거나 트랜잭션 중 재검증에 실패하면 `status="unavailable"`도 반환합니다. 화면 API는 두 경우 모두 `prediction_id=null`로 전달합니다. DB의 `coupon_shown`은 서버의 안내 처리 기록입니다. 브라우저가 실제로 안내를 표시했는지는 별도로 확인합니다.

- **오류 응답:** `401`, `422`, `499` (`Coupon client disconnected`), `503` (`Coupon database unavailable`)

---

## 6. 대체 추천·과부하·장애 복구 규칙

### 6.1 대체 인기 목록을 고를 때의 빈 목록 방지

1. **목록 출처와 기준 시각** — FastAPI는 시작할 때 이미지 내장 기본본(`fallback_base.json`)을 SHA-256으로 검증합니다. 객체 저장소 읽기가 설정되면 실행 ID나 실제 시각 모드가 바뀔 때와 이후 60초 간격으로 `fallback/<run_id>/manifest.json`을 확인합니다. 재생 중에는 요청의 `replay_at`을 넘지 않는 `data_cutoff` 중 최신 목록을 사용합니다. 실제 시각 모드에서는 `REC_FALLBACK_LIVE_RUN_ID` 또는 마지막으로 관측한 재생 실행 ID의 최신 목록을 조회하며 재생 시각으로 제한하지 않습니다. 이 ID는 목록 게시자를 찾는 데 쓰며, 실제 시각 행동의 `replay_run_id`는 계속 `null`입니다.
   - **#286 로컬 변경**에서는 온라인 일 배치의 게시 명세를 재생 Redis DB 0의 `rec:day-close:{run_id}:manifest`에서 읽습니다. RustFS에서는 선택한 버전의 `popular.json`과 체크섬만 읽습니다. 객체 저장소만 쓰는 단독 게시 방식은 기존 경로를 유지합니다.
   - 일별 게시 확인 기록이 없거나 마감 시각이 중복되면 새 목록을 채택하지 않습니다. 실행 ID와 기준 시각이 유효한 이전 목록이 없으면 이미지 기본본을 사용합니다. 실제 시각 모드로 전환한 첫 요청부터 다른 실행의 목록을 제외합니다. 재생 없이 시작하려면 `REC_FALLBACK_LIVE_RUN_ID`를 지정해야 합니다.
2. **상품 채움 순서:** `category_key` 상품 카테고리 순위(최대 50개) → `overall` 순위(최대 200개) 순으로 `current_product_id`, 구매 이력, `excluded_ids`를 제외하고 최대 `limit`개를 채웁니다.
3. **대체 인기 목록 선택 단계의 빈 목록 방지:** 선택된 재생 목록에서 제외 후 0건이 되면 이미지 기본본(`base`)으로 다시 시도하고, 기본본까지 모두 제외된 경우에만 `fallback_exclusions_relaxed` 경고를 남기고 1개를 반환합니다. 이 규칙은 대체 인기 목록을 고르는 단계에 한정되며 모든 API 응답의 비어 있지 않음을 보장하지 않습니다. 홈 개인화에서 근거·가격 조건을 통과한 상품이 없거나(2.2절), 상세에서 이웃이 모두 제외되거나 `unavailable`인 경우(2.3절)에는 빈 목록을 반환합니다. 상세의 `detail_no_neighbors` 인기 대체에서도 구매·현재 상품 제외를 다시 적용하고, 화면 API에서 홈 인기 영역은 가격, 분류를 선택한 상품 목록은 가격과 분류를 다시 검사하므로 최종 목록이 비어 있을 수 있습니다.

### 6.2 `fallback_reason` 전체 목록 (`FallbackReason` 30종 + 예외명)

#### 요청·준비 (4종)

| `fallback_reason` | 발생 조건 |
|---|---|
| `screen_requested_popular` | `popular_only=true` 요청 |
| `bundle_unavailable` | 유효한 추천 모델 묶음 미로드 |
| `personalization_unavailable` | 개인화 읽기/순위 함수 미등록 |
| `clock_unavailable` | `replay_status`·`replay_run_id`·`replay_at` 조합 오류 |

#### 세션·반영·상세 입력 (11종)

| `fallback_reason` | 발생 조건 |
|---|---|
| `no_session` | 온라인 스토어에 현재 세션 없음 |
| `action_pending` | 브라우저 `pending`이 아직 해소되지 않음 |
| `action_not_applied` | `last_action_position` 또는 구매 위치 미도달 |
| `session_changed` | 읽기 중 세션·관심·구매 위치·리비전 변경 |
| `empty_session_events` | 현재 세션 이벤트 목록이 비어 있음 |
| `incomplete_session_history` | 세션 첫 이벤트 ID 불일치 또는 `event_count` 부족 |
| `session_features_unavailable` | 세션 피처 누락 또는 기준 시각 역전 |
| `invalid_session_features` | 압축 관심 상품 손상 등 온라인 피처 오류 |
| `detail_context_mismatch` | `detail` 화면 마지막 행동과 `current_product_id` 불일치 |
| `detail_no_neighbors` | 상세 상품의 상품 관계 테이블(`rec.item_neighbor`) 이웃 없음 |
| `detail_inputs_unavailable` | 상세 추천 입력 읽기·검증 오류(`KeyError`/`ValueError` 등) |

#### 과부하·예산·지연 (5종)

| `fallback_reason` | 발생 조건 |
|---|---|
| `overloaded` | `REC_MAX_PERSONALIZED_INFLIGHT` 동시 처리 상한 도달 |
| `rank_budget` | 남은 시간이 `REC_MIN_RANK_BUDGET_S` 미만이라 실행 포기 |
| `redis_timeout` | 시계 또는 Redis 온라인 스토어 조회 시간 초과 |
| `dependency_timeout` | 전체 요청 기한 전 하위 의존성 대기 `TimeoutError` |
| `deadline` | `REC_REQUEST_TIMEOUT_S`(기본 4.5초) 전체 기한 초과 |

#### 저장소·배치·랭킹·예외 (10종 + 예외명)

| `fallback_reason` | 발생 조건 |
|---|---|
| `redis_not_ready` | `rec:redis:recovered` 미승인 또는 처리 중 Redis 재시작 |
| `feature_store_unavailable` | 타임아웃 외 Redis 연결 거절 등 온라인 스토어 오류 |
| `candidate_batch_changed` | 읽기 중 일 배치 메타데이터 불일치·변경 |
| `catalog_unavailable` | 상품 카탈로그(`catalog.product_history`) 조회 실패 |
| `anchor_product_unavailable` | 기준 상품이 카탈로그에 없음 |
| `candidate_features_unavailable` | 후보/배치 피처 Redis 조회 실패 |
| `popularity_batch_mismatch` | 후보 배치 시각과 7일 인기 목록 `as_of` 시각 불일치 |
| `ranking_inputs_unavailable` | 랭커 입력 구성 중 `KeyError`/`TypeError`/`ValueError` |
| `ranking_unavailable` | LightGBM 점수 계산 오류(`LightGBMError`) |
| `no_recommendations` | 제외 후 일반 순위 결과가 비어 있는 경우. `recommendation_basis`가 `personalized` 또는 `product_relations`이면 빈 목록을 정상 응답으로 유지 |
| `<예외 클래스명>` | `BundleUnavailable`, `RedisError`, `DatabaseError`, `PoolTimeout`, `ConnectionError`, `OSError` 발생 시 클래스명 기록 |

### 6.3 과부하 보호·타임아웃 집계·PostgreSQL 자동 전환 재시도

- **전체 추천 한도**는 홈·목록·상세가 공유합니다. 워커별 한도는 `REC_MAX_RECOMMENDATIONS_PER_POD`(기본 64)를 `WEB_CONCURRENCY`로 나눈 몫입니다. 워커가 2개이면 각 32건까지 처리합니다. 응답 전송 중인 요청도 포함합니다. 한도가 차면 내부 API는 대기 없이 HTTP `503`과 `Retry-After: 1`을 반환하며, Django는 이를 화면 API의 HTTP `502`로 변환합니다.
- **개인화와 상세 추천의 동시 처리 한도**는 워커당 `REC_MAX_PERSONALIZED_INFLIGHT`(기본 5, 0이면 제한 해제)입니다. 이 한도에 도달하면 내부 API는 HTTP `200`과 `fallback_reason="overloaded"`를 반환합니다. 홈·목록 개인화는 `status="fallback"`과 대체 인기 목록, 상세는 `status="unavailable"`과 빈 목록을 받습니다. 인기 목록만 요청하면 이 한도를 적용하지 않습니다.
- **순위 계산**에는 기본 요청 기한 `REC_REQUEST_TIMEOUT_S=4.5`초와 워커별 스레드 수 `REC_RANK_CONCURRENCY=4`가 적용됩니다. 남은 시간이 `REC_MIN_RANK_BUDGET_S`(기본 0초)보다 짧으면 `rank_budget` 사유로 대체 추천을 반환합니다.
- **시간 초과 지표 집계 (`app.state.timeout_counts`):** `redis_timeout`, `dependency_timeout`, `deadline`, `redis_not_ready` 4종과 합계 `total`을 프로세스별로 누적하며, 연결 거절(`feature_store_unavailable`)은 시간 초과로 세지 않습니다.
- **PostgreSQL 자동 전환 재시도:** 연결 오류와 SQLSTATE `25006`, `57P01`·`57P02`·`57P03`, `08xxx`에 한해 트랜잭션 밖에서 최대 3회 추가 재시도(대기 `0.2`, `0.5`, `1.0`초, 총 4회)합니다. 문법·권한·고유 제약 오류와 쿼리 시간 초과는 재시도하지 않습니다.
