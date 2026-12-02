# Django 손님 상점 · FR-SVC-01

## 개발 환경 실행

1. 이 디렉터리에서 `.env.example`을 `.env`로 복사.
2. `DJANGO_SECRET_KEY`와 `POSTGRES_PASSWORD`에 서로 다른 임의의 비밀값 설정. 각 값 생성 예시 — `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
3. `docker compose up -d --build` 실행. PostgreSQL 마이그레이션 후 웹 서버 기동. 개발 PC 접속 주소 — <http://127.0.0.1:8005/store/>.
4. VM에서 외부 접속이 필요하면 `WEB_BIND_ADDRESS`에 공개할 인터페이스 주소, `DJANGO_ALLOWED_HOSTS`에 접속용 호스트명 또는 IP 설정. 개발용 Django 서버 구성.

## 사용자 흐름

- 상품 목록·상세·장바구니에서 브랜드·카테고리·가격 표시. 초기 예시 상품은 `0006_public_sample_products` 이후 실제 공용 카탈로그 ID(`1004856`, `1004767`, `1005115`, `4804056`)를 사용해 행동 토픽으로 음수 상품 ID 없이 전송한다.
- Django 서명 쿠키 `deskroom_session`으로 손님 식별. PostgreSQL에 수량과 행동 ID 저장.
- 같은 손님·같은 행동 ID 재전송 시 1회 반영. 수량 변경·삭제·전체 비우기 지원. 재생 시각을 되돌린 뒤에도 이미 담긴 상품의 수량 감소·삭제는 허용한다.
- 장바구니 이행 `0004_team_cart_schema`와 `0005_cart_action_purchase`, `0006_public_sample_products`는 `web.cart`, `web.cart_line`, `web.cart_action` 테이블을 생성하고 구매 행동(`purchase`) 제약 및 공용 양수 `catalog_id` 예시 상품을 반영한다.
- 기존 설치에서 `0004_team_cart_schema`를 적용할 때는 DB 백업 후 웹과 워커를 중지한 상태에서 이관하며, 기존 `public.store_*` 데이터는 조건에 따라 이관하거나 `web_cart_legacy_0003` 스키마에 보관한다.
- **장바구니 Redis 복원 절차:** `python manage.py run_cart_worker --restore`는 실행 중인 **다른 모든 `run_cart_worker` 컨테이너·프로세스를 중지한 뒤 단독으로 실행**한다(예: `docker compose stop worker` → `docker compose run --rm worker python manage.py run_cart_worker --restore --once` → `docker compose up -d worker`). 동시 실행 중 `--restore`를 돌리면 다른 워커의 증분 반영과 복원 초기화가 겹쳐 수량이 어긋날 수 있다.
- 워커에서 커밋된 행동을 Redis에 비동기 반영. 내부 추천 API 골격은 아래 연결 시험에서 사용.

| 요청 | 용도 |
| --- | --- |
| GET `/store/`, `/store/products/<상품 ID>/`, `/store/cart/` | 목록·상세·장바구니 |
| GET `/api/cart/` | 현재 손님 장바구니 |
| POST `/api/behavior/view/` | 실제 상품 상세 조회를 보내고 Kafka가 확인한 토픽·파티션·오프셋 반환 |
| POST `/api/behavior/cart/` | 장바구니 담기 행동을 Kafka에 보내고 토픽·파티션·오프셋 반환 |
| POST `/api/behavior/purchase/` | 결제 없는 구매 확정 행동을 상품별로 Kafka에 보내고 토픽·파티션·오프셋 반환 |
| POST `/api/feedback/impression/`, `/api/feedback/click/` | 추천 카드 노출·클릭 로그를 `rec_feedback` 토픽에 보내고 확인 위치 반환 |
| POST `/api/cart/add/`, `/api/cart/remove/` | 상품 ID와 행동 ID로 담기·삭제 |
| POST `/api/cart/update/` | 상품 ID·수량·행동 ID로 수량 지정 |
| POST `/api/cart/clear/` | 행동 ID로 전체 비우기 |

변경 요청은 같은 브라우저 세션의 CSRF 토큰을 `X-CSRFToken` 헤더에 전달. 장바구니 요청은 동작에 따라 JSON 본문에 `product_id`, `quantity`, `event_id`(UUID)를 담는다.

상세 조회에는 브라우저가 발급한 `event_id`(`web:<UUID>`)·`sequence`·`product_id`·`raw_session_id`를 보낸다. Django는 분석용 쿠키 `web_session_id`와 세션 값을 대조한다. 실행 환경의 `KAFKA_BOOTSTRAP_SERVERS`에는 Django에서 접속 가능한 브로커 주소를, `REDIS_URL`에는 재생 상태 해시 `rec:clock:current`가 있는 DB 0 주소를 지정한다. 재생 중·운영자 일시정지에는 `rec_behavior`, 재생이 없을 때는 `rec_behavior_live`를 사용한다. 두 토픽은 브로커에 미리 준비한다.

## 추천 서버 연결 시험

- 개발 PC에서 첫 실행 시 `web/`에서 `python -c "from pathlib import Path; import secrets; Path('.env.recommendation-token').open('x').write(secrets.token_urlsafe(48))"` 실행. 그 뒤 `docker compose -f compose.yaml -f compose.recommendations.yaml up -d --build`로 기동.
- PC 2 추천 서버는 `web/recommendation_api/`를 빌드 컨텍스트로 사용. 실행 명령은 `uvicorn main:app --host 0.0.0.0 --port 8000 --no-access-log`. PC 3 웹 VM에서 접근 가능한 내부 포트를 인프라 담당과 지정.
- PC 3 Django에 `RECOMMENDATION_API_HOST=192.168.0.231:<합의한 내부 포트>` 설정. 두 앱에 같은 임의 토큰을 `/run/secrets/recommendation_token` 파일로 읽기 전용 제공. **내부 호출(PC 3 → PC 2)은 사설망·VPN 내부 구간에 한해 평문 HTTP로 호출하며, 외부 공개 망에서는 직접 노출하지 않고 Bearer 내부 토큰으로만 인증합니다.** 팀 VM의 기존 DB·Redis 설정과 Ansible 배포 구성을 사용. 이 연결에 추가 DB 마이그레이션 없음.
- 배포 후 PC 3 웹 주소에서 `GET /api/recommendations/` 요청. Django가 내부 토큰으로 PC 2의 `POST /internal/recommendations`를 호출. 개인화 묶음이나 피처가 준비되지 않은 연결 시험에서는 HTTP 200, `is_fallback=true`, 상품 번호와 카드 정보가 담긴 인기 목록을 확인한다. 두 서버 로그와 응답의 `request_id`를 대조한다.
- `REC_REQUEST_TIMEOUT_S`는 FastAPI의 요청 기한(기본 4.5초)이다. 두 서버에 같은 값을 설정한다. Django의 연결 시도 한도는 2초이며, 연결 후 응답을 기다릴 때는 요청 기한에 1초를 더해 FastAPI가 시간 초과 때 만든 대체 추천도 받을 수 있게 한다.

### 현재 세션을 반영한 추천 (#182)

- 실제 개인화에는 `REC_BUNDLE_BUCKET`, `REC_CURRENT_KEY`, `REC_RELATION_DSN`을 함께 지정한다. DB 연결 사용자는 준비된 `rec.item_neighbor`, `rec.recommendation_relation_version`, 과거 시점의 `catalog.product_history`를 읽을 수 있어야 한다. S3 호환 저장소는 기존 자격 증명과 `REC_S3_ENDPOINT_URL`을 사용한다. 모델과 온라인 피처가 준비되기 전에는 기존 대체 추천을 제공한다.
- 추천 API의 `REC_FEATURE_REDIS_URL`은 DE가 반영한 Redis 주소다. Sentinel이면 `REC_FEATURE_SENTINELS`에 쉼표로 구분한 호스트·포트, `REC_FEATURE_MASTER_NAME`에 마스터 이름을 설정한다. 인증을 사용하는 Sentinel 구성은 컨테이너에 `REC_FEATURE_SENTINEL_PASSWORD`, `REC_FEATURE_REDIS_USER`, `REC_FEATURE_REDIS_PASSWORD`를 필요한 범위에서 제공한다. 재생은 DB 0, 재생 없음은 DB 1을 쓴다. `REC_FEATURE_DEFINITION_VERSION`은 DE 일 배치 정의 버전이며 기본값은 `1`이다. 모델 묶음의 피처 스키마 버전은 해당 묶음에서 읽는다. 재생 없이 시작하는 환경에서는 `REC_FALLBACK_LIVE_RUN_ID`에 실시간 인기 목록을 게시하는 실행 ID를 지정한다. 상품 배치와 게시된 전체 인기 목록의 기준 시각이 다르면 대체 추천을 사용한다.
- 이미지의 `online_features/` 두 Python 파일은 이재원 님의 `feat;#135` 커밋 `28ba0d83`에서 가져왔다. 패키지를 갱신할 때는 같은 커밋의 `__init__.py`와 `interest.py`를 함께 반영한다. 순위 계산은 Dockerfile에 고정한 팀 모델 커밋 `8485e321`을 사용한다. [DE 조회 패키지·README](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/tree/28ba0d83e954eba74374be60d744484b736fb11e/data-pipeline/data06/online_features) · [PR #136](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/pull/136)
- 웹은 확인한 브라우저 세션과 마지막 행동의 Kafka 위치, 요청의 기준 시각을 전달한다. API는 그 위치까지 반영된 세션에서 조회·담기·구매 순서와 회원·브라우저의 최근 30일 구매 상품을 읽는다. 같은 모델 묶음의 관계표와 18개 피처로 순위를 계산하고, 행동이 대기 중이거나 리비전을 확인할 수 없으면 대체 추천을 반환한다.
- 팀 환경에서는 웹이 보내는 v2 행동을 DE가 읽고 같은 Redis에 반영하는지 확인해야 한다. 위 PR의 정제 입력 검사는 v1을 받는다. [DE 정제 입력](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/28ba0d83e954eba74374be60d744484b736fb11e/data-pipeline/data06/refined.py#L181-L206)

### 구매 전환 예측과 다음 화면 (#183)

- 추천 API 컨테이너에 DB 설계 4.3·A.3의 `conversion.prediction`을 읽고 저장할 `rec_api` 연결 주소를 `CONVERSION_DATABASE_DSN`으로 제공한다. `CONVERSION_MODEL_SOURCE`에는 ML 담당이 전달한 작은 모델의 `receipt.json`과 `logistic.json`이 함께 있는 호스트 디렉터리를 지정한다. Compose는 이 디렉터리를 `/models/conversion`에 읽기 전용으로 연결한다. 프로세스는 시작할 때 모델 해시와 입력 버전을 확인한다.
- 처리 작업이 공통 내부 토큰으로 `POST /internal/conversion-predictions`를 호출한다. v2 메시지와 기존 DE v1의 UTC 시각 필드 네 개를 받는다. 응답은 최초 예측 ID·확률·모델 버전·피처 리비전을 담는다. 같은 행동의 재전송은 저장된 결과를 재사용한다. 식별할 수 없는 요청은 422, 모델이나 DB를 사용할 수 없는 새 요청은 503으로 응답한다.
- 홈·목록·장바구니는 `GET /api/screen/reflection/`으로 화면을 열기 전까지 보낸 행동의 Kafka 위치를 확인한다. `REFLECTION_POLL_INTERVAL_MS` 기본값은 300, `REFLECTION_TIMEOUT_MS` 기본값은 10000이다. 홈·목록은 추천을 표시하고, 장바구니는 쿠폰만 확인한다. 반영 확인 때 발급한 확인서와 같은 브라우저의 CSRF 토큰으로 `POST /api/screen/coupon/`을 호출한다. 구매 표시를 읽지 못하면 쿠폰 조회를 생략한다.
- 브라우저 성능 항목 `rec.screen.first_recommendation_response`는 추천 JSON을 받은 때, `rec.screen.first_card_visible`은 보이는 탭의 화면 안에 카드가 들어온 때를 기록한다. 새 문서는 탐색 시작 시각, 복원한 문서는 복원 시각이 기준이다. 두 항목의 `detail.request_id`로 추천 API 응답과 대조할 수 있다.
