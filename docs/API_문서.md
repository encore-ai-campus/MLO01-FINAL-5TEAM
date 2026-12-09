# 실시간 상품 추천 · 구매 전환 예측 API 문서

| 항목 | 내용 |
|---|---|
| 요구사항 | `FR-SVC-03` (연계: `FR-SVC-04`, `FR-SVC-05`, `FR-PUR-01`) |
| Plane 이슈 | `#228` (`[4주-백엔드-05] [문서] API 문서`) |
| 기준 코드 | `MLO01-FINAL-5TEAM` `dev` (`4e1e28e9`, 웹·추천 API 최신 변경 `a6365cfb`, 2026-12-09 확인) |
| 문서 상태 | PM 검수 제출본 (12-10 전달 대상) |

---

## 1. 개요 및 호출 경계

서비스 API는 브라우저가 직접 호출하는 **화면 API(Django)** 와 클러스터 내부에서만 호출하는 **내부 API(FastAPI)** 로 나뉩니다.

| 구분 | 화면 API (Django) | 내부 API (FastAPI) | 호출 주체 | 주요 저장소 | 기본 시간 제한 |
|---|---|---|---|---|---|
| 추천 | `GET /api/recommendations/` | `POST /internal/recommendations` | 브라우저 → Django → FastAPI | Redis(온라인 스토어·시계), PostgreSQL(`rec`·`catalog`), RustFS/이미지(모델·대체 목록) | Django 연결 2초 / 읽기 5.5초, FastAPI 4.5초(`REC_REQUEST_TIMEOUT_S`) |
| 구매 전환 예측 | — | `POST /internal/conversion-predictions` | 예측 요청 처리 작업(`conversion_request_worker.py`) → FastAPI | PostgreSQL(`conversion.prediction`), Kafka(`rec_feedback`), RustFS/로컬(모델) | FastAPI 5초 |
| 반영 확인 | `GET /api/screen/reflection/` | `POST /internal/screen/reflection` | 브라우저 → Django → FastAPI | Redis(`rec:clock:current`, `rec:feat:current_session:*`, `rec:redis:recovered`) | Django 읽기 2초, FastAPI 4.5초 |
| 쿠폰 조회 | `POST /api/screen/coupon/` | `POST /internal/screen/coupon` | 브라우저 → Django → FastAPI | Redis(반영·구매 재확인), PostgreSQL(`conversion.prediction`) | Django 읽기 5.5초, FastAPI 4.5초 |
| 모델 버전 조회 | — | `GET /internal/model-version/{name}` | 재학습 작업·운영 점검 → FastAPI | FastAPI 프로세스 메모리 스냅샷 | — |

### 1.1 공통 보안·추적·버전 고정 규칙

- **내부망 비공개 및 인증:** `/internal/*` 경로는 클러스터 내부에만 공개하며 OpenAPI 문서를 비활성화합니다(`openapi_url=None`). 모든 `/internal/*` 호출은 `/run/secrets/recommendation_token` 값과 일치하는 `Authorization: Bearer <token>` 헤더가 필수입니다(상수 시간 비교).
- **요청 추적 ID (`X-Request-ID`):** 내부 API는 `X-Request-ID` 헤더의 UUID를 모든 응답 헤더 `X-Request-ID`로 반환합니다. 헤더를 생략하면 서버가 UUID v4를 발급하고, UUID 형식이 잘못되면 `422`를 반환합니다.
- **요청 단위 모델 버전 고정:** `POST /internal/recommendations`는 인증 직후 메모리 내 추천 모델 묶음 참조를 한 번 고정해 응답 완료까지 유지합니다(요청 도중 버전 혼용 방지).
- **캐시 금지:** 화면 API 3종(`recommendations`, `reflection`, `coupon`) 및 CSRF 갱신 응답은 `@never_cache`로 캐시하지 않으며, `/internal/model-version/{name}`은 `Cache-Control: no-store` 헤더를 반환합니다.

---

## 2. 추천 API

### 2.1 화면 API: `GET /api/recommendations/`

브라우저가 추천 카드를 요청할 때 Django가 화면 문맥과 Redis 재생 시계를 붙여 내부 추천 API를 호출합니다.

- **허용 화면 (`page`):** `home`, `list`(`catalog` 화면), `detail` (`cart` 화면은 `403`으로 거부)
- **요청 쿠키·헤더**

| 위치 | 이름 | 필수 | 형식 및 검증 규칙 |
|---|---|---|---|
| Cookie | `deskroom_session` | 조건부 | Django 서명 장바구니 세션 쿠키 (`X-Recommendation-Context` 사용 시 필수) |
| Cookie | `web_session_id` | 조건부 | UUID v4 문자열 (`X-Recommendation-Context` 사용 시 필수) |
| Header | `X-Recommendation-Context` | 선택* | Django 서명 토큰(유효기간 30일, `guest_id` + `web_session_id` 바인딩). `page`, `category_key`, `current_product_id` 포함 |
| Header | `X-Action-Checkpoint` | 선택* | 1024자 이하 JSON 문자열. 정확히 `{"pending": bool, "last_action_position": {"run_id": str \| null, "partition": int, "offset": int} \| null}` 키만 허용 |
| Header | `X-Recommendation-Mode` | 선택 | 값이 `"popular"`이고 문맥 헤더가 있으면 내부 요청에 `popular_only: true` 설정 |

\* `X-Recommendation-Context`와 `X-Action-Checkpoint`를 **둘 다 생략**하면 빈 문맥(`{}`)으로 호출할 수 있습니다. 둘 중 하나만 전달하거나 서명·형식이 어긋나면 `403` 또는 `400`을 반환합니다.

- **Django 전달 변환 및 응답 후처리**
  - 문맥이 유효하면 `raw_session_id: "web-<web_session_id>"`, 로그인 사용자면 `user_id: "web-<pk>"`를 추가합니다.
  - `REDIS_URL`에서 재생 시계를 읽어 `replay_status`, `replay_run_id`, `replay_at`을 채웁니다. 시계를 읽지 못하면 `replay_status: "clock_unavailable"`을, Redis 시간 초과면 `clock_failure_reason: "redis_timeout"`을 추가로 전달합니다.
  - 내부 응답의 `screen_session_id`·`screen_writer_run_id`는 브라우저에 그대로 노출하지 않고 제거한 뒤, HMAC-SHA256 기반 `session_scope` 필드로 치환해 반환합니다.

- **오류 응답 (`GET /api/recommendations/`)**

| HTTP 상태 | 발생 조건 | 응답 본문 예시 |
|---|---|---|
| `400` | `X-Action-Checkpoint` 누락(문맥 헤더만 존재), 1024자 초과, JSON·키·자료형·범위 오류 | `{"request_id": "<uuid>", "detail": "행동 수신 확인 값을 확인해 주세요."}` |
| `403` | `X-Recommendation-Context` 서명 불일치·만료, 쿠키 누락, `cart` 화면에서 호출 | `{"request_id": "<uuid>", "detail": "화면 세션을 확인해 주세요."}` |
| `502` | 내부 FastAPI가 HTTP `200` 이외 상태 반환 | `{"request_id": "<uuid>", "detail": "추천 API를 호출할 수 없습니다."}` |
| `503` | 내부 FastAPI 연결 실패, 읽기 타임아웃, 응답 `request_id` 불일치 | `{"request_id": "<uuid>", "detail": "추천 API를 호출할 수 없습니다."}` |

---

### 2.2 내부 API: `POST /internal/recommendations`

- **요청 헤더:** `Authorization: Bearer <token>` (필수), `X-Request-ID: <uuid>` (선택)
- **요청 본문 (`RecommendationInput`, `extra="allow"`, 빈 본문 `{}` 허용)**

| 필드 | 자료형 | 기본값 / 필수 | 설명 및 제약 |
|---|---|---|---|
| `source` | `"web" \| "replay" \| "loadtest"` | `"web"` | 요청 출처 |
| `popular_only` | `boolean` | `false` | `true`면 개인화 생략 후 `screen_requested_popular` 대체 추천 반환 |
| `session_id` | `string \| null` | `null` | 필요 시 전달하는 세션 ID |
| `raw_session_id` | `string \| null` | `null` | `1..256`자. 비재생 웹 경로의 온라인 스토어 조회 키 |
| `user_id` | `string \| null` | `null` | `1..256`자. `source="replay"`일 때는 숫자 문자열 필수 |
| `pending` | `boolean \| null` | `null` | 브라우저 대기 행동 유무(`web` 경로는 `false` 필수) |
| `last_action_position` | `object \| null` | `null` | `{"run_id": str \| null, "partition": 0..2^31-1, "offset": 0..2^63-1}` |
| `page` | `string \| null` | `null` | 화면 구분(`home`, `list`, `detail` 등) |
| `category_key` | `string \| null` | `null` | 카테고리 대체 인기 순위 조회 키 |
| `current_product_id` | `integer \| null` | `null` | 양의 정수. 상세 화면에서 제외 및 맥락 대조에 사용 |
| `excluded_ids` | `integer[]` | `[]` | 추천 결과에서 숨길 양의 정수 상품 ID 목록 |
| `limit` | `integer` | `10` | 반환 개수(`1..10`) |
| `replay_status` | `string \| null` | `null` | `"no_replay"`, `"replaying"`, `"operator_paused"`, `"clock_unavailable"` 등 |
| `clock_failure_reason` | `"redis_timeout" \| null` | `null` | `"redis_timeout"`이면 즉시 `redis_timeout` 대체 추천 반환 |
| `replay_run_id` | `string \| null` | `null` | 재생 실행 ID (`no_replay`일 때 `null`) |
| `replay_at` | `string (ISO 8601 UTC) \| null` | `null` | 타임존 포함 시각. 별칭 `replay_clock_at`, `replay_time_utc` 허용 |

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

- **정상 개인화 응답 (`HTTP 200`, `status: "ok"`, `is_fallback: false`)**

| 필드 | 자료형 | 설명 |
|---|---|---|
| `request_id` | `string (uuid)` | 요청 추적 ID |
| `status` | `"ok"` | 정상 개인화 상태 |
| `is_fallback` | `false` | 대체 추천 여부 |
| `rec_model_version` | `string` | 고정된 추천 모델 배포 버전 |
| `retriever_version` | `string` | 고정된 상품 관계 테이블(`rec.item_neighbor`) 버전 |
| `ranker_version` | `string \| null` | 랭커 아티팩트 SHA-256 (`recommend_hybrid` 결합 방식일 때 문자열, `keep_rules` 규칙 순서일 때 `null`) |
| `ranking_mode` | `string` | 평가 판정 파일에 따라 `"cart_recent_purchase_popularity"`(`keep_rules`) 또는 `"protected_interest_then_lightgbm"`(`recommend_hybrid`) |
| `candidate_count` | `integer` | 모델 점수 계산에 투입된 후보 수(최대 100) |
| `feature_count` | `integer` | 모델 입력 피처 수(`18`) |
| `recommendations` | `string[]` | 추천 상품 ID 목록(최대 `limit`개) |
| `items` | `object[]` | `item_id`(str), `rank`(1부터), `reason`(아래 5종), `brand`(str), `category`(str), `price`(number \| null, 원본 `0`은 `null`) |
| `feature_revision` | `string` | 세션 피처 리비전(`run_id:partition:offset`) |
| `feature_as_of_at` | `string` | 후보/인기 배치 기준 시각 |
| `feature_read_at` | `string` | 피처 읽기 기준 시각 |
| `interest_day_revisions` | `object \| null` | 일별 관심 상품 리비전 맵 |
| `interest7d_as_of_at` | `string \| null` | 최근 7일 관심 배치 기준 시각 |
| `occurred_at` | `string` | 세션 마지막 행동 시각 |
| `session` | `object` | `{"as_of": str, "available_at": str}` |
| `screen_session_id`, `screen_writer_run_id` | `string` (조건부) | 비재생 `raw_session_id` 요청 시 내부 반환(Django가 `session_scope`로 변환 후 제거) |
| `session_id`, `feature_record` | `string` / `object` (조건부) | `source="replay"`일 때만 포함 |

- **`items[].reason` 5종 (`ml/rec_model/inference.py`):**
  1. `"이번 세션에서 관심을 보인 상품"` (`session_interest`)
  2. `"이전 세션에서 관심을 보인 상품"` (`prior_visit_interest`)
  3. `"최근 관심 상품과 함께 관심받은 상품"` (`cf`)
  4. `"최근 구매 인기 상품"` (`purchase_popular`)
  5. `"추천 정보가 부족해 상품 목록에서 보충"` (`catalog_fallback`)

```json
{
  "request_id": "8e17b959-a57d-4d2a-9f11-5ec5327336eb",
  "status": "ok",
  "is_fallback": false,
  "rec_model_version": "rec-2026.12.01-1",
  "retriever_version": "cf-b1856bfc664063fb2ea4",
  "ranker_version": "6595e06b00000000000000000000000000000000000000000000000000000000",
  "ranking_mode": "protected_interest_then_lightgbm",
  "candidate_count": 100,
  "feature_count": 18,
  "recommendations": ["1005115", "1004856"],
  "items": [
    {
      "item_id": "1005115",
      "rank": 1,
      "reason": "이번 세션에서 관심을 보인 상품",
      "brand": "apple",
      "category": "electronics.smartphone",
      "price": 916.25
    },
    {
      "item_id": "1004856",
      "rank": 2,
      "reason": "최근 관심 상품과 함께 관심받은 상품",
      "brand": "samsung",
      "category": "electronics.smartphone",
      "price": null
    }
  ],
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

  - 위 예시는 내부 API(`POST /internal/recommendations`) 응답입니다. 화면 API(`GET /api/recommendations/`) 응답에서는 `screen_session_id`와 `screen_writer_run_id`가 제거되고 대신 `"session_scope": "<64자리 hmac-sha256>"`가 반환됩니다.

  - 평가 판정이 `keep_rules`인 경우에는 모델 점수를 계산하지 않으며, 응답의 `"ranking_mode"`가 `"cart_recent_purchase_popularity"`, `"ranker_version"`이 `null`로 내려가고 `candidate_count`·`feature_count`는 ML 선택 함수가 반환한 실제 값을 유지합니다.

- **순위 선택 파일 검증 규칙 (PR `#242` 반영)**
  - `REC_RANKING_SELECTION_FILE`(컨테이너 내 `serving-selection.json` 읽기 전용 마운트 경로)과 `REC_RANKING_SELECTION_SHA256` 환경변수가 필수입니다. `read_selection`·`selected_mode`·`rank_selected_team_request`가 선택 파일 체크섬과 요청에 고정한 모델·정책·관계표(`retriever_version`)를 대조합니다.
  - 설정 누락, 파일 읽기 실패, JSON 오류, 체크섬·모델·정책·관계표 불일치 시 새 개인화 묶음 로드를 거부하고 경고 로그(`ranking_selection_rejected reason=...` 또는 `ranking_bundle_rejected`)를 남깁니다.
  - 초기 기동 시 실패하면 모든 추천 요청을 대체 추천(`is_fallback: true`, `fallback_reason: "bundle_unavailable"`)으로 응답하고 `GET /internal/model-version/rec_model`은 `503`을 반환합니다. 모델 갱신 중 실패하면 직전 검증 묶음을 유지하며, 선택 파일·해시 변경 뒤에는 API 프로세스를 재시작합니다.
  - 입력 코드 해시는 Python 3.12·3.13·3.14에서 동일한 해시를 내도록 교차 버전 AST 호환을 적용합니다.

- **대체 추천 응답 (`HTTP 200`, `status: "fallback"`, `is_fallback: true`)**
  - 저장소 장애·미준비·타임아웃·과부하 시 HTTP `200`으로 대체 인기 목록을 반환합니다. `items`에는 대체 인기 목록의 메타데이터(`product_id`, `rank`, `buyer_count`, `category_id`, `category_code`, `brand`, `price`)가 담깁니다.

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
    }
  ]
}
```

- **오류 응답 (`POST /internal/recommendations`)**

| HTTP 상태 | 발생 조건 | 응답 본문 |
|---|---|---|
| `401` | Bearer 토큰 누락 또는 불일치 (`WWW-Authenticate: Bearer`) | `{"detail": "Internal service authentication required"}` |
| `422` | `X-Request-ID` 형식 오류 또는 요청 JSON 스키마 검증 실패 | `{"detail": "Invalid X-Request-ID"}` 또는 `{"detail": "Invalid recommendation request"}` |
| `499` | 처리 중 클라이언트 연결 단절 | 빈 본문 |

---

### 2.3 보조 조회: `GET /internal/model-version/{name}`

현재 FastAPI 워커 프로세스 메모리에 실제로 로드된 모델 스냅샷만 반환합니다(저장소 포인터로 로드 완료를 대신 보고하지 않음).

- **인증:** `Authorization: Bearer <token>` 필수, `Cache-Control: no-store` 반환.
- **응답 규칙**
  - `name = "rec_model"`: `200` `{"rec_model_version": "<버전>", "bundle_sha256": "<64자리 sha256>"}` / 미로드(순위 선택 파일 누락·불일치로 묶음 로드가 거부된 경우 포함) 시 `503` (`"Recommendation model is not loaded"`)
  - `name = "conversion_model"`: `200` `{"conversion_model_version": "<버전>", "model_sha256": "<64자리 sha256>", "bundle_sha256": "<64자리 sha256 | null>"}` / 미로드 시 `503` (`"Conversion model is not loaded"`)
  - 그 외 `name`: `404` (`"Unknown model"`), 인증 실패 `401`, `X-Request-ID` 오류 `422`.

---

## 3. 구매 전환 예측 API (`POST /internal/conversion-predictions`)

예측 요청 처리 작업(`conversion_request_worker.py`)이 Kafka `rec_conversion_request` 토픽 메시지를 읽어 내부 토큰으로 호출합니다. 온라인 스토어(Redis)를 읽지 않고 요청에 실린 입력으로 확률을 계산해 PostgreSQL(`conversion.prediction`)에 저장합니다.

### 3.1 요청 헤더 및 본문

- **헤더:** `Authorization: Bearer <token>` (필수), `X-Request-ID: <uuid>` (선택)
- **스키마 버전 호환:** `schema_version`은 `"2"`가 기본입니다. `"1"`은 시각 필드 4종(`event_time_utc`→`occurred_at`, `replay_time_utc`→`replay_clock_at`, `input_time_utc`→`input_occurred_at`, `produced_at_utc`→`produced_at`)을 자동 변환하며, v1·v2 필드를 섞어 보내면 `422`로 거절합니다.

| 구분 | 필드 | 자료형 / 제약 | 설명 |
|---|---|---|---|
| 봉투(필수) | `schema_version` | `"2"` (또는 `"1"`) | 스키마 버전 (`strict=True`) |
| 봉투(필수) | `source` | `"web" \| "loadtest" \| "replay" \| "test"` | 요청 출처 |
| 봉투(필수) | `replay_run_id` | `string \| null` | 비공백 문자열(`source="replay"`일 때 필수) |
| 봉투(필수) | `user_id` | `string \| null` | 사용자 ID (`replay`/`loadtest`는 형식 제한) |
| 봉투(필수) | `raw_session_id` | `string \| null` | 원본 세션 키 (`web`/`loadtest`일 때 필수) |
| 봉투(필수) | `session_id` | `string` | 세션 ID (세션 첫 통과 행동 ID) |
| 봉투(필수) | `event_id` | `string` | 행동 이벤트 ID |
| 봉투(필수) | `sequence` | `integer` (`0..2^63-1`) | 행동 순번 (`web`은 `1` 이상) |
| 봉투(필수) | `event_type` | `"view" \| "cart"` | 예측 대상 행동 유형 |
| 봉투(필수) | `occurred_at`, `replay_clock_at`, `produced_at` | `string (UTC ms)` | `T` 포함, UTC 오프셋 0, 밀리초 정밀도(`microsecond % 1000 == 0`) |
| 입력(검증 대상) | `input_event_id`, `input_occurred_at` | `string` / `UTC ms` | 각각 `event_id`, `occurred_at`과 일치해야 정상 예측 |
| 입력(검증 대상) | `input_version` | `string` | 모델 기대값 `"sequence-input-v1"`과 일치해야 정상 예측 |
| 입력(검증 대상) | `feature_revision` | `string` | 비공백 문자열(피처 리비전 보존) |
| 입력(검증 대상) | `inputs` | `object` | 정확히 아래 6개 키 포함 |

- **`inputs` 6개 키 (`libs/features/purchase_sequence.py` · `ml/conversion_model/models/logistic/model.py`):**
  1. `sequence_actions`: `1..5` 정수
  2. `same_product_view_run`: `0..sequence_actions` 정수
  3. `product_switch_rate`: `0..1` 실수(`switches / (sequence_actions - 1)`)
  4. `returned_to_product`: `0` 또는 `1`
  5. `last_pair`: `"start"` 또는 `<view|cart>_<view|cart>_<same|other>` (또는 `"unknown"`)
  6. `product_pattern`: `"A"`, `"AA"`, `"AB"`, `"AAA"`, `"AAB"`, `"ABA"`, `"ABB"`, `"ABC"`, `"unknown"` 중 하나

- **출처별 식별자 규칙 (`valid_source_identity`, 불일치 시 `422`):**
  - `web`: `sequence >= 1`, `event_id`/`session_id`=`web:<uuid>`, `raw_session_id`=`web-<uuid>`, `user_id`=`null` 또는 `web-<숫자>`
  - `loadtest`: `event_id`·`session_id`=`load:<tag>:<seq>`, `raw_session_id`=`load-<tag>-<숫자>`, `user_id`=`load-<tag>`
  - `replay`: `event_id`=`<prefix>:<sequence>`, `session_id`=`<prefix>:<seq>`, `user_id`=숫자 문자열
  - `test`: 별도 정규식 제한 없음(`rec_feedback` 발행 및 복구 제외)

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

- **응답 헤더**
  - `X-Request-ID`: 요청 추적 UUID
  - `X-Conversion-Input-Conflict`: `"true"` 또는 `"false"` — 동일 `(source, replay_run_id, event_id)` 재전송 시 기존 저장 행의 `inputs`, `input_version`, `feature_revision`, `user_id`, `session_id`, `occurred_at` 중 하나라도 다르면 `"true"`

- **응답 본문 13개 필드**

| 필드 | 자료형 | 설명 |
|---|---|---|
| `prediction_id` | `string (uuid)` | 예측 고유 식별자 |
| `status` | `"ok" \| "invalid_input"` | 정상 예측 또는 입력 오류 저장 결과 |
| `reason` | `string \| null` | `ok`일 때 `null`, `invalid_input`일 때 오류 사유 5종 중 하나 |
| `purchase_probability` | `number \| null` | 구매 전환 확률 (`0.0 ~ 1.0`). `invalid_input`이면 `null` |
| `coupon_eligible` | `boolean` | `0.10 <= purchase_probability < 0.30`이면 `true`, 아니면 `false` (`#226` PR `#243`: `0.09999999999999999`·`0.1`·`0.29999999999999993`·`0.3` 4개 경계 검증 완료) |
| `conversion_model_version` | `string` | 사용된 구매 전환 예측 모델 버전(`conversion-YYYY.MM.DD-N`) |
| `input_version` | `string` | 입력 계약 버전(`"sequence-input-v1"`) |
| `feature_revision` | `string \| null` | 요청의 피처 리비전 |
| `model_format` | `string` | 모델 포맷(`"sequence-logistic-v1"` 등) |
| `model_artifact_sha256` | `string` | 모델 아티팩트 SHA-256 |
| `model_bundle_sha256` | `string \| null` | `purchase.json` 묶음 SHA-256 (구형 로컬 인계 파일만 `null`) |
| `coupon_rule_version` | `"coupon-v1"` | 쿠폰 판정 규칙 버전 |
| `label_version` | `"purchase-label-v3"` | 학습 라벨 버전 |

- **`invalid_input` 5종 (HTTP `200` 저장·반환, 재전송 시 저장된 결과 재사용):**

| `reason` | 발생 조건 |
|---|---|
| `input_event_mismatch` | `input_event_id != event_id` 또는 `input_occurred_at != occurred_at` |
| `invalid_input_version` | `input_version != model.input_version` |
| `invalid_feature_revision` | `feature_revision` 누락·공백·NUL 문자 |
| `invalid_input_fields` | `inputs`가 딕셔너리가 아니거나 6개 키 집합과 불일치 |
| `invalid_sequence_features` | 6개 피처 값 범위 또는 행동 순서 일관성(`possible_inputs`) 위반 |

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
  "model_artifact_sha256": "e6d348dc36da8ee6cadac998034378025c4f2efc5ee816fc6dd36220bc9aacc3",
  "model_bundle_sha256": "1c197410ff4f945daed603f4ab6e63a8ab625f31addcfcfc356df29425284d9b",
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
  "model_artifact_sha256": "e6d348dc36da8ee6cadac998034378025c4f2efc5ee816fc6dd36220bc9aacc3",
  "model_bundle_sha256": "1c197410ff4f945daed603f4ab6e63a8ab625f31addcfcfc356df29425284d9b",
  "coupon_rule_version": "coupon-v1",
  "label_version": "purchase-label-v3"
}
```

### 3.3 멱등 저장·쿠폰 선점·피드백 발행 및 오류 응답

- **중복 방지:** `(source, replay_run_id, event_id)`에 걸린 `predictions_one_per_event` 제약으로 동일 행동 재전송 시 모델을 재실행하지 않고 최초 저장 결과를 반환합니다.
- **세션당 쿠폰 1회 선점:** `coupon_eligible=true`이면 `predictions_one_coupon_per_session` 고유 제약 아래 서브트랜잭션으로 `coupon_claimed_at = clock_timestamp()`, `coupon_shown = NULL`을 기록합니다. 이미 다른 예측이 선점했다면 쿠폰 선점만 롤백하고 예측 행(`status="ok"`)은 유지합니다.
- **피드백 발행 및 복구:** `source != "test"`이고 `published_at IS NULL`이면 `rec_feedback` 토픽(`acks=all`, 키는 `replay`면 `user_id`·그 외 `raw_session_id`, `log_type="prediction"`)에 발행 확인 후 `published_at`을 기록합니다. 발행이 실패하면 `503`을 반환하되 DB 행은 유지하며, 백그라운드 복구 루프(`5`초 이상 경과 행, 회당 최대 `20`건, `1`초 간격, `FOR UPDATE SKIP LOCKED`)가 원래 `prediction_id`로 재발행합니다.

| HTTP 상태 | 발생 조건 | 응답 본문 / 처리 작업 동작 |
|---|---|---|
| `401` | Bearer 토큰 누락 또는 불일치 | `{"detail": "Internal service authentication required"}` (처리 작업 설정 오류 집계·재시도) |
| `422` | `X-Request-ID` 오류, 봉투 스키마/버전 혼용 오류, 출처별 식별자 규칙 위반 | `Invalid X-Request-ID` / `Invalid prediction request envelope` / `Invalid prediction source identifiers` (본문·식별자 `422`는 실패 토픽 `rec_conversion_request_failed`로 격리) |
| `503` | 예측 DB 풀 없음, 모델 미로드, Kafka 발행기 없음/타임아웃, DB/시간 초과 | `Conversion database unavailable` / `Conversion model unavailable` / `Prediction feedback publisher unavailable` / `Prediction storage temporarily unavailable` (처리 작업 백오프 재시도) |

---

## 4. 반영 확인 API

브라우저가 화면을 열기 전까지 보낸 마지막 행동이 Kafka를 거쳐 Redis 온라인 스토어에 반영됐는지 폴링으로 확인합니다.

### 4.1 화면 API: `GET /api/screen/reflection/`

- **허용 화면 (PR `#242` 반영):** `home`, `list`, `cart`, `detail`
- **요청 쿠키·헤더:** `deskroom_session`, `web_session_id`, `X-Recommendation-Context`, `X-Action-Checkpoint` (추천 화면 API와 동일)
- **클라이언트 폴링 기본값:** 간격 `300ms`(`REFLECTION_POLL_INTERVAL_MS`), 최대 대기 `10000ms`(`REFLECTION_TIMEOUT_MS`)
- **동작 규칙:**
  - Django가 Redis 시계(`replaying`, `operator_paused`, `no_replay`만 허용)와 구매 위치 마커(`last_purchase_position`)를 읽어 내부 `/internal/screen/reflection`을 호출합니다(읽기 타임아웃 2초). 시계·마커·내부 API 통신 오류 시에도 HTTP `200`에 `status: "unavailable"`을 반환해 화면이 멈추지 않게 합니다.
  - **`detail` 화면 전용 규칙:** `page == "detail"`일 때는 구매 위치 마커(`last_purchase_position`) 확인을 생략하고, `status == "applied"`여도 `coupon_token`을 발급하지 않고 항상 `null`을 반환합니다. 브라우저는 상세 화면에서도 최대 10초 반영 확인 폴링 후 추천을 1회 요청하며, 쿠폰 조회 및 타임아웃 시 이전 추천 목록 캐시 재사용은 수행하지 않습니다.

- **응답 (`HTTP 200`)**

| 필드 | 자료형 | 설명 |
|---|---|---|
| `status` | `"pending" \| "applied" \| "no_session" \| "unavailable"` | 반영 상태 |
| `session_scope` | `string \| null` | HMAC-SHA256 세션 범위 해시 |
| `coupon_token` | `string \| null` | `status="applied"`이고 `can_check_coupon=true`일 때 발급되는 서명 토큰(유효기간 `max(1, REFLECTION_TIMEOUT_MS/1000)`초, 기본 10초) |

```json
{
  "status": "applied",
  "session_scope": "b7f2c1a04d9e8f1234567890abcdef1234567890abcdef1234567890abcdef12",
  "coupon_token": "W3JlaGVhcnNhbC0yMDI2MTIwOSIsIndyaXRlci0xIiwid2ViOjEyMzQiXQ:1t..."
}
```

- **오류 응답 (`GET /api/screen/reflection/`):** `400` (`{"error": "행동 수신 확인 값을 확인해 주세요."}`), `403` (`{"error": "화면 세션을 확인해 주세요."}`)

### 4.2 내부 API: `POST /internal/screen/reflection`

- **요청 헤더:** `Authorization: Bearer <token>` (필수), `X-Request-ID: <uuid>` (선택)
- **요청 본문 (`ScreenQuery`, `extra="forbid"`)**

| 필드 | 자료형 / 제약 | 설명 |
|---|---|---|
| `raw_session_id` | `string` (`^web-[0-9a-f]{8}-...` UUID v4) | 브라우저 원본 세션 키 |
| `pending` | `boolean` (`strict=True`) | 브라우저 미확인 대기 행동 유무 |
| `last_action_position` | `object \| null` | `{"run_id": str \| null, "partition": int, "offset": int}` |
| `last_purchase_position` | `object \| null` (기본 `null`) | 구매 행동 반영 여부를 함께 확인할 마지막 구매 위치 |
| `replay_status` | `"no_replay" \| "replaying" \| "operator_paused"` | 재생 상태 (`no_replay`면 `replay_run_id`는 `null`, 그 외에는 비공백 필수) |
| `replay_run_id` | `string \| null` (최대 255자) | 재생 실행 ID |
| `replay_at` | `string (AwareDatetime)` | 기준 시각 |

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

- **상태 4종 및 `can_check_coupon` 판정 규칙**

| `status` | 판정 조건 |
|---|---|
| `no_session` | `last_action_position == null`이고 `pending == false`인 경우, 또는 반영 완료(`applied`) 상태인데 `session_id`가 비어 있거나 마지막 수락 시각으로부터 `30분`을 초과한 경우 |
| `pending` | 현재 세션 레코드·처리 위치가 없거나, `ack.run_id != replay_run_id`, 파티션 불일치, `processed_position`이 아직 `last_action_position`(및 `last_purchase_position`)에 도달하지 못한 경우 |
| `applied` | `last_action_position`과 `last_purchase_position` 모두 반영되고, `0 <= replay_at - last_accepted_at <= 30분`이며, 전·후 `rec:redis:recovered` 확인(`redis_run_id`)이 일치한 경우 |
| `unavailable` | `replay_status`와 `replay_run_id` 모순, `last_purchase_position.run_id != replay_run_id`, 시간 역전(`age < 0`), Redis 복구 미완료/장애/타임아웃(`4.5`초) |

  - **`can_check_coupon` 판정:** `status == "applied"`이고 현재 세션 해시(`rec:feat:current_session:{raw_session_id}`)의 `session_id`, `processed_position`, `purchased`를 다시 읽어 `purchased == "0"`이 명시적으로 확인된 경우에만 `true`입니다(미기록을 `0`으로 간주하지 않음).

- **응답 (`HTTP 200`):** `{"request_id": "<uuid>", "status": "applied", "session_id": "web:...", "writer_run_id": "...", "can_check_coupon": true}`
- **오류 응답:** `401` (`Internal service authentication required`), `422` (`Invalid X-Request-ID` 또는 `ScreenQuery` 검증 실패)

---

## 5. 쿠폰 조회 API

반영 확인에서 `can_check_coupon=true`로 확인된 현재 세션(아직 구매하지 않은 세션)에 선점된 쿠폰이 있으면 최대 1회 노출로 확정하고 `prediction_id`를 반환합니다.

### 5.1 화면 API: `POST /api/screen/coupon/`

- **허용 화면:** `home`, `list`, `cart` (`detail` 화면에서 호출 시 `403`으로 거부)
- **화면 호출 규칙:** `home`·`list` 화면은 반영 확인 후 추천과 쿠폰을 모두 조회하고, `cart` 화면은 추천 없이 쿠폰만 조회하며, `detail` 화면은 쿠폰을 조회하지 않습니다(`#226` PR `#243`에서 새로고침·화면 이동·2탭 동시·적격 예측 8건 동시 선점 1건·쿠폰 조회 8건 동시 확정 1건의 세션당 1회 `T-CPN-01` 동작 검증 완료).
- **요청 쿠키·헤더**
  - `deskroom_session`, `web_session_id` (Cookie)
  - `X-CSRFToken`: Django CSRF 토큰 (실패 시 `403`, `{"error": "...", "code": "csrf_rejected"}` — 브라우저는 `GET /api/screen/csrf/`에 `X-Web-Session: web-<web_session_id>` 헤더를 실어 CSRF 쿠키를 1회 갱신 후 재시도)
  - `X-Recommendation-Context`, `X-Action-Checkpoint`
  - `X-Coupon-Context`: `GET /api/screen/reflection/`에서 받은 `coupon_token` (최대 4096자, `X-Recommendation-Context`·`user_id`·`last_action_position`에 바인딩, `max_age` 기본 10초)
- **응답 (`HTTP 200`):** `{"prediction_id": "<uuid>" | null}` (선점된 쿠폰이 없거나 미반영·실행 변경·장애 시 `null` 반환)
- **오류 응답:** `400` (`{"error": "행동 수신 확인 값을 확인해 주세요."}`), `403` (`{"error": "쿠폰 조회를 위한 화면 반영 확인이 필요합니다."}` 또는 `code: "csrf_rejected"`)

### 5.2 내부 API: `POST /internal/screen/coupon`

- **요청 본문 (`CouponQuery`):** `ScreenQuery` 모든 필드 + `expected_session_id`(1~255자) + `expected_writer_run_id`(1~255자)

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

- **확정 절차 및 동시성/단절 방어**
  1. 요청 진입 시 연결 끊김 여부를 확인하고, Redis 상태를 조회해 `status == "applied"`, `can_check_coupon == true`, `session_id == expected_session_id`, `writer_run_id == expected_writer_run_id` 및 `redis_run_id`를 검증합니다.
  2. PostgreSQL 트랜잭션 내에서 Redis 상태를 재검증(`recheck()`)한 뒤 `conversion.prediction`을 1건 갱신합니다:
     - 조건: `source = 'web' AND replay_run_id IS NOT DISTINCT FROM %s AND session_id = %s AND (raw_session_id IS NULL OR raw_session_id = %s) AND occurred_at <= %s AND coupon_claimed_at IS NOT NULL AND coupon_shown IS NULL`
     - 갱신: `SET coupon_shown = TRUE, coupon_shown_at = clock_timestamp() RETURNING prediction_id`
  3. **커밋 직전 최종 방어:** 커밋 직전에 Redis 상태(`redis_run_id`·`purchased="0"`)와 클라이언트 연결 상태를 한 번 더 확인합니다. Redis가 바뀌었으면 트랜잭션을 롤백하고 `status: "unavailable"`, `prediction_id: null`을 반환하며, 클라이언트가 이미 끊겼으면 트랜잭션을 롤백하고 `499`를 반환합니다.
- **응답 (`HTTP 200`):** `{"request_id": "<uuid>", "prediction_id": "<uuid>" | null}` (Redis 재확인 실패 시 `"status": "unavailable"` 포함)

```json
{
  "request_id": "7b8c9d0e-1111-4222-8333-444455556666",
  "prediction_id": "2c9d8f40-3f7a-4b92-8e1a-1234567890ab"
}
```
- **오류 응답:** `401`, `422`, `499` (`Coupon client disconnected`), `503` (`Coupon database unavailable` — DB 풀 없음, PostgreSQL 오류·풀/요청 타임아웃)

---

## 6. 대체 추천·과부하·장애 복구 규칙

### 6.1 대체 인기 목록 선택 및 빈 목록 0건(`T-FB-01`) 보장

1. **목록 출처:** FastAPI 시작 시 이미지 내장 기본본(`fallback_base.json`, SHA-256 검증, `2019-11-01T00:00:00Z`)을 로드하고, 백그라운드에서 60초마다 S3/RustFS `fallback/<run_id>/manifest.json`의 최신 유효 목록(`data_cutoff <= replay_at`)을 검증 후 교체합니다.
2. **상품 채움 순서:** `category_key` 카테고리 순위(최대 50개) → `overall` 순위(최대 200개) 순으로 `current_product_id`, 구매 이력, `excluded_ids`를 제외하고 최대 `limit`개를 채웁니다.
3. **빈 목록 0건 보장:**
   - 선택된 재생 인기 목록에서 제외 후 0건이 되면 이미지 기본본(`base`)으로 한 번 더 시도합니다(제외 목록 유지).
   - 기본본까지 모두 제외된 경우에만 `fallback_exclusions_relaxed` 경고를 남기고 1개를 반환합니다(다른 상품이 있으면 현재 보고 있는 `current_product_id`는 계속 회피).

### 6.2 `fallback_reason` 전체 목록 (`serving_tasks.py` `FallbackReason` 28종 + 예외명)

| 범주 | `fallback_reason` 값 | 발생 조건 |
|---|---|---|
| 요청·준비 | `screen_requested_popular` | `popular_only=true` 요청 |
| 요청·준비 | `bundle_unavailable` | 유효한 추천 모델 묶음 미로드 |
| 요청·준비 | `personalization_unavailable` | 개인화 읽기/순위 함수 미등록 |
| 요청·준비 | `clock_unavailable` | `replay_status`·`replay_run_id`·`replay_at` 조합이 유효하지 않음 |
| 세션·반영 | `no_session` | 온라인 스토어에 현재 세션 없음(또는 `replay` 숫자 `user_id` 누락) |
| 세션·반영 | `action_pending` | 브라우저 `pending`이 아직 해소되지 않음 |
| 세션·반영 | `action_not_applied` | `last_action_position` 미도달, 상세 상품 ID 불일치, 처리 위치 형식 오류 |
| 세션·반영 | `session_changed` | 읽기(`WATCH`/`MULTI`) 도중 세션·일별 관심·구매 위치·리비전 변경 |
| 세션·반영 | `empty_session_events` | 현재 세션 이벤트 목록이 비어 있음 |
| 세션·반영 | `incomplete_session_history` | 세션 첫 이벤트 ID 불일치 또는 `event_count` 부족으로 이력 절단 감지 |
| 세션·반영 | `session_features_unavailable` | 세션 피처 해시 누락 또는 `as_of`/`available_at > feature_read_at` |
| 세션·반영 | `invalid_session_features` | 압축 관심 상품 손상 등 온라인 피처 역직렬화·자료형 오류 |
| 세션·반영 | `detail_context_mismatch` | `detail` 화면에서 마지막 행동이 `view`가 아니거나 `current_product_id` 불일치 |
| 과부하·예산·지연 | `overloaded` | `REC_MAX_PERSONALIZED_INFLIGHT` 동시 처리 상한 도달 |
| 과부하·예산·지연 | `rank_budget` | 남은 시간이 `REC_MIN_RANK_BUDGET_S` 미만이라 스레드 풀 슬롯 포기 |
| 과부하·예산·지연 | `redis_timeout` | 시계 또는 Redis 온라인 스토어 조회 시간 초과 |
| 과부하·예산·지연 | `dependency_timeout` | 전체 요청 기한 전 하위 의존성 대기 `TimeoutError` |
| 과부하·예산·지연 | `deadline` | `REC_REQUEST_TIMEOUT_S`(기본 4.5초) 전체 요청 기한 초과 |
| 저장소·배치·랭킹 | `redis_not_ready` | `rec:redis:recovered` 미승인, `redis_run_id` 불일치 또는 처리 중 Redis 재시작 |
| 저장소·배치·랭킹 | `feature_store_unavailable` | 타임아웃 외 Redis 연결 거절 등 온라인 스토어 오류 |
| 저장소·배치·랭킹 | `candidate_batch_changed` | 읽기 중 일 배치 메타데이터 불일치·변경 |
| 저장소·배치·랭킹 | `catalog_unavailable` | 상품 카탈로그(`catalog.product_history`) 조회 실패·누락 |
| 저장소·배치·랭킹 | `anchor_product_unavailable` | 기준(마지막) 행동 상품이 카탈로그에 없음 |
| 저장소·배치·랭킹 | `candidate_features_unavailable` | 후보/배치 피처 Redis 조회 실패 |
| 저장소·배치·랭킹 | `popularity_batch_mismatch` | 후보 배치 시각과 게시된 7일 인기 목록 `as_of` 시각 불일치 |
| 저장소·배치·랭킹 | `ranking_inputs_unavailable` | 랭커 입력 구성 중 `KeyError`/`TypeError`/`ValueError` 발생 |
| 저장소·배치·랭킹 | `ranking_unavailable` | LightGBM 점수 계산 오류(`LightGBMError`) |
| 저장소·배치·랭킹 | `no_recommendations` | 개인화 결과에 `excluded_ids` 제외 후 남은 상품이 0개 |
| 런타임 예외 | `<예외 클래스명>` | 위 분기 밖 `BundleUnavailable`, `RedisError`, `DatabaseError`, `PoolTimeout`, `ConnectionError`, `OSError` 발생 시 `type(exc).__name__` 기록 |

### 6.3 과부하 보호·타임아웃 집계·PostgreSQL 자동 전환 재시도

- **과부하·동시성 제어:** 기본 요청 기한 `REC_REQUEST_TIMEOUT_S=4.5`초, 랭킹 스레드 풀 `REC_RANK_CONCURRENCY=4`, `REC_MAX_PERSONALIZED_INFLIGHT`·`REC_MIN_RANK_BUDGET_S`(기본 `0`, 비활성) 설정 시 초과분은 오류 대신 대체 추천(`overloaded`, `rank_budget`)으로 응답합니다.
- **시간 초과 지표 집계 (`app.state.timeout_counts`):** `redis_timeout`, `dependency_timeout`, `deadline`, `redis_not_ready` 4종과 합계 `total`을 프로세스별로 누적하며 `recommendation_fallback` 로그에 `fallback_reason`, `timeout_count`, `reason_count`를 남깁니다. 연결 거절(`feature_store_unavailable`)은 시간 초과로 세지 않습니다.
- **PostgreSQL 자동 전환 재시도 (`pg_retry.py` / `db_retry.py`):** 연결 오류(`OperationalError` 등)와 SQLSTATE `25006`(읽기 전용), `57P01`·`57P02`·`57P03`(종료/복구 중), `08xxx`(연결 예외)에 한해 트랜잭션 밖에서 최대 3회 추가 재시도(대기 `0.2`, `0.5`, `1.0`초, 총 4회)합니다. 문법·권한·고유 제약 오류와 쿼리 시간 초과는 재시도하지 않습니다.
