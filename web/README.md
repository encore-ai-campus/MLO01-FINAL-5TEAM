# Django 손님 상점 · FR-SVC-01

## 개발 환경 실행

1. 이 디렉터리에서 `.env.example`을 `.env`로 복사.
2. `DJANGO_SECRET_KEY`와 `POSTGRES_PASSWORD`에 서로 다른 임의의 비밀값 설정. 각 값 생성 예시 — `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
3. `docker compose up -d --build` 실행. PostgreSQL 마이그레이션 후 웹 서버 기동. 개발 PC 접속 주소 — <http://127.0.0.1:8005/store/>.
4. VM에서 외부 접속이 필요하면 `WEB_BIND_ADDRESS`에 공개할 인터페이스 주소, `DJANGO_ALLOWED_HOSTS`에 접속용 호스트명 또는 IP 설정. 개발용 Django 서버 구성.

HTTPS 프록시 뒤에서는 브라우저의 원래 요청 방식이 Django까지 전달되어야 CSRF 검사가 정상 동작한다. `DJANGO_TRUST_PROXY_HEADERS=1`은 **Django 직접 접근을 막고 신뢰 프록시가 외부 `X-Forwarded-Proto`를 제거·재설정한 경우에만** 사용한다(기본값 `0`). Nginx가 TLS를 종료하면 `$scheme`으로 덮어쓴다. cloudflared·로드 밸런서가 TLS를 종료하면 그 경로만 Nginx에 접근하게 하고, TLS 종료점이 검증해 설정한 값을 전달한다. 내부 HTTP 구간의 `$scheme`으로 원래 HTTPS를 덮어쓰거나 외부 헤더를 그대로 신뢰하면 안 된다. 이 설정은 배포 환경에서 별도로 확인해야 한다.

## 사용자 흐름

- 상품 목록·상세·장바구니에서 브랜드·카테고리·가격 표시. 초기 예시 상품은 `0006_public_sample_products` 이후 실제 공용 카탈로그 ID(`1004856`, `1004767`, `1005115`, `4804056`)를 사용해 행동 토픽으로 음수 상품 ID 없이 전송한다.
- Django 서명 쿠키 `deskroom_session`으로 손님 식별. PostgreSQL에 수량과 행동 ID 저장.
- 같은 손님·같은 행동 ID 재전송 시 1회 반영. 수량 변경·삭제·전체 비우기 지원. 재생 시각을 되돌린 뒤에도 이미 담긴 상품의 수량 감소·삭제는 허용한다.
- 구매 영수증은 Redis에 보관한다. 기록 유실 후 같은 구매를 재전송하면 기존 `web.cart_action`의 모든 이벤트 ID·상품·수량·구매 유형이 일치할 때 `purchase_completed`와 "구매는 완료되었습니다."를 반환한다. 브라우저는 해당 구매를 대기열에서 지우고 안내한다. 일부만 일치하거나 값이 다르면 409를 유지하며, 사라진 영수증·Kafka 확인 위치는 복원하지 않는다. 이 변경에 신규 테이블이나 마이그레이션은 없다.
- 장바구니 이행 `0004_team_cart_schema`와 `0005_cart_action_purchase`, `0006_public_sample_products`는 `web.cart`, `web.cart_line`, `web.cart_action` 테이블을 생성하고 구매 행동(`purchase`) 제약 및 공용 양수 `catalog_id` 예시 상품을 반영한다.
- `?at=` 과거 조회는 읽기 전용이며 현재 화면 링크로 이동한 뒤 구매한다. 장바구니 품목 수는 담기와 구매에서 같은 상한을 사용한다.
- 기존 설치에서 `0004_team_cart_schema`를 적용할 때는 DB 백업 후 웹과 워커를 중지한 상태에서 이관하며, 기존 `public.store_*` 데이터는 조건에 따라 이관하거나 `web_cart_legacy_0003` 스키마에 보관한다.
- **장바구니 Redis 복원 절차:** 같은 PostgreSQL DB의 트랜잭션 범위 advisory lock으로 복원과 일반 워커의 Redis 반영을 서로 배제한다. 일반 워커는 공유 잠금으로 서로 다른 장바구니를 병렬 처리하고, 복원 중에는 다음 회차까지 대기한다. 복원은 배타 잠금을 즉시 얻지 못하면 Redis에 손대지 않고 명확한 오류로 종료한다. 동시 복원도 거절하며 성공·실패·연결 종료 때 잠금은 자동 해제된다. 복원을 확실히 시작하려면 **다른 모든 `run_cart_worker` 컨테이너·프로세스를 중지한 뒤 단독으로 실행**한다(예: `docker compose stop worker` → `docker compose run --rm worker python manage.py run_cart_worker --restore --once` → `docker compose up -d worker`). 잠금에 참여하지 않는 이전 버전 워커도 반드시 정지한다. 복원의 기존 키 삭제·버전 설정·행동 재생은 한 번의 Redis MULTI/EXEC에 모아 네트워크 단절 때 부분 재생 상태가 노출되지 않게 한다. 다만 Redis 명령 실행 오류를 되돌리는 분산 트랜잭션은 아니므로 복원이 실패하면 워커를 재개하기 전에 복원을 다시 완료한다.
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

상세 조회에는 브라우저가 발급한 `event_id`(`web:<UUID>`)·`sequence`·`product_id`·`raw_session_id`를 보낸다. Django는 분석용 쿠키 `web_session_id`와 세션 값을 대조한다. 실행 환경의 `KAFKA_BOOTSTRAP_SERVERS`에는 Django에서 접속 가능한 브로커 주소를, `REDIS_URL`에는 재생 상태 해시 `rec:clock:current`가 있는 DB 0 주소를 지정한다. 두 토픽을 브로커에 미리 준비하고 Django의 `SCREEN_BEHAVIOR_SCOPE`로 화면 동작을 선택한다.

- `auto`(기본값)는 재생 중·운영자 일시정지에는 `rec_behavior`, 재생이 없을 때는 `rec_behavior_live`를 사용한다. 일 배치 대기 중에는 새 행동을 차단한다.
- `live`는 백그라운드 재생과 일 배치 상태와 무관하게 Redis 관측 시각으로 상품을 조회한다. 행동은 재생 실행 ID 없이 `rec_behavior_live`에 발행하고 노출·클릭은 기존 `rec_feedback`을 사용한다.
- 지정한 값이 잘못됐거나 Redis 관측에 실패하면 새 행동을 발행하지 않는다.

#224 구매 안내와 대기 한도는 PM 확정 기준이며, 문구는 `static/cart_common.js`의 `purchasePolicy`에서 관리한다. Django 환경변수 `PURCHASE_TIMEOUT_MS`(기본 `12000`, 양의 정수) → `data-purchase-timeout-ms`로 앞 행동 대기를 포함한 전체 구매 대기 한도를 전달한다. 시간 초과는 구매 취소가 아니며 같은 구매·이벤트 ID를 유지한다. 일부 상품 전송 후 503은 `code=purchase_partial`, `acknowledged`, `total`, `checkout_id`를 반환한다. 진행률을 조회하지 못했거나 전체 전송 뒤 DB 확정 여부를 모르면 `purchase_unknown`이며, 확인하지 못한 ACK 개수는 `null`이다. 행동·피드백 재전송은 영구 거절(`400·404·409·415·422`)을 `rejected`에 집계하고 제거한다. 유효한 분석 쿠키와 요청의 세션 값이 다른 조회·담기·피드백은 발행 작업에 들어가기 전에 `403`, `code=session_mismatch`와 해당 `event_id` 또는 `log_id`를 반환한다. 브라우저는 상태·코드·요청 ID가 모두 일치할 때만 그 항목을 즉시 `rejected`에 한 번 집계하고 다음 항목을 보낸다. 거절된 노출의 종속 클릭도 별도 한 건으로 집계하며 만료·상한 초과 수에는 더하지 않는다. 일반 `401·403`과 구매의 세션 거절은 원문을 대기열에 보존한다. CSRF 검증 실패는 `403 code=csrf_rejected`를 반환하며, 브라우저는 행동별 `csrfRefreshAttempted`를 저장한 뒤 GET `/api/screen/csrf/`에 `X-Web-Session`을 보내 보안 토큰 갱신을 한 번 시도한다. 이 주소는 현재 분석 쿠키와 헤더가 일치할 때 CSRF 쿠키만 발급한다. 갱신 후 같은 이벤트 ID·순번·구매 번호·본문으로 재전송하며 최초 `queuedAt`을 유지한다. 갱신 실패·지속 거절이면 기존 백오프 재시도를 유지하고 최초 등록 후 10분에 `dropped_expired`로 집계한다. 세션·실행 변경 시 옛 행동의 재전송을 중단한다. 구매의 이전 부분 전송·결과 미확인 상태를 세션 거절만으로 실패로 확정하지 않는다. 재생 실행 변경·로그아웃은 대기열과 반영 위치·추천 캐시·미확인 장바구니 요청을 정리하고, 비로그인→로그인·일시적인 시계 조회 실패·동일 실행·인증의 동시 탭 초기화는 유지한다.

실행 전환은 Redis `TIME`과 현재 상태를 같은 읽기 전용 Lua 명령으로 관측한 `data-scope-observed-at`(UTC 소수 6자리)을 비교한다. 같은 실행·인증 상태의 늦은 HTML은 공유 관측 시각을 되돌리지 않고 현재 세대에 참여한다. 다른 실행의 지연 HTML·시각 역행·동률은 현재 scope와 대기열을 보존한 채 차단한다. 구형 scope에 관측 시각이 없거나 HTML의 시각이 누락되어 실행 전환 순서를 확인할 수 없으면 잠금을 놓고 기존 페이지를 한 번 GET으로 재확인하며, 실패·불일치·그 사이 다른 탭의 전환에서는 지우지 않는다. ACK의 실행 불일치는 자기 세대의 대기열만 정리하고, 실행 ID·관측 시각은 다음 정상 페이지 관측으로 확정한다. 추가 Redis 키나 기록은 만들지 않는다.

브라우저 저장소의 읽기·쓰기 오류가 실행 중 발생하면 마지막 대기열·순번·ACK를 활성 탭 메모리에 보존하고 탭별 순번으로 전환한다. 이 상태에서 탭을 닫은 뒤의 복원은 보장하지 않는다. 초기 구매 복원은 공유 세대 확인 뒤 실행하며, 실행 전환 중 구매는 안내와 함께 비활성화한다.

## 추천 서버 연결 시험

- `PROMETHEUS_MULTIPROC_DIR`는 API 실행 한 개가 전용 잠금으로 소유한다. 시작 시 지표 파일만 정리하고 마운트 디렉터리·무관 파일은 유지한다. 같은 경로를 쓰는 두 번째 실행은 정리 전에 거절한다. 기본 시작 명령을 사용할 때 잠금이 서버 종료까지 유지된다.
- 이미지의 고정 ML 코드에 필요한 `product_category`와 입력 버전 산출 원문을 함께 넣는다. 입력 버전은 이미지와 같은 Python 런타임에서 공식 AST 산식으로 계산해 대조한다. 체크섬만 맞고 실행 코드와 입력 버전이 다른 묶음은 등록하지 않는다.
- 개인화 카드에도 카탈로그 브랜드·카테고리·가격을 전달하며, 원본 가격 0의 ‘가격 정보 없음’ 규칙은 유지한다. 피처 조회 시각의 밀리초를 보존하고 같은 실행의 늦은 요청이 공유 대체 목록 시각을 되돌리지 않게 한다.

- 개발 PC에서 첫 실행 시 `web/`에서 `python -c "from pathlib import Path; import secrets; Path('.env.recommendation-token').open('x').write(secrets.token_urlsafe(48))"` 실행. 그 뒤 `docker compose -f compose.yaml -f compose.recommendations.yaml up -d --build`로 기동.
- PC 2 추천 서버는 `web/recommendation_api/`를 기본 빌드 컨텍스트로, 같은 체크아웃의 `data-pipeline/data06/`과 `ml/rec_model/`을 각각 `feature_reader`, `recommendation_model` 추가 컨텍스트로 사용한다. Compose는 API와 구매 전환 예측 워커 빌드에 이 경로들을 연결한다. 수동 빌드는 저장소 루트에서 `docker build --build-context feature_reader=./data-pipeline/data06 --build-context recommendation_model=./ml/rec_model -t recommendation-api:local ./web/recommendation_api`로 실행한다(추가 컨텍스트를 지원하는 BuildKit 및 Compose 필요). 실행 명령은 `python -m serving_metrics uvicorn main:app --host 0.0.0.0 --port 8000 --no-access-log`이며, 지표 디렉터리 잠금을 유지한 채 API를 시작한다. PC 3 웹 VM에서 접근 가능한 내부 포트를 인프라 담당과 지정.
- PC 3 Django에 `RECOMMENDATION_API_HOST=192.168.0.231:<합의한 내부 포트>` 설정. 두 앱에 같은 임의 토큰을 `/run/secrets/recommendation_token` 파일로 읽기 전용 제공. **내부 호출(PC 3 → PC 2)은 사설망·VPN 내부 구간에 한해 평문 HTTP로 호출하며, 외부 공개 망에서는 직접 노출하지 않고 Bearer 내부 토큰으로만 인증합니다.** 팀 VM의 기존 DB·Redis 설정과 Ansible 배포 구성을 사용. 이 연결에 추가 DB 마이그레이션 없음.
- 배포 후 PC 3 웹 주소에서 `GET /api/recommendations/` 요청. Django가 내부 토큰으로 PC 2의 `POST /internal/recommendations`를 호출. 개인화 묶음이나 피처가 준비되지 않은 연결 시험에서는 HTTP 200, `is_fallback=true`, 상품 번호와 카드 정보가 담긴 인기 목록을 확인한다. 두 서버 로그와 응답의 `request_id`를 대조한다.
- `REC_REQUEST_TIMEOUT_S`는 FastAPI의 요청 기한(기본 4.5초)이다. 두 서버에 같은 값을 설정한다. Django의 연결 시도 한도는 2초이며, 연결 후 응답을 기다릴 때는 요청 기한에 1초를 더해 FastAPI가 시간 초과 때 만든 대체 추천도 받을 수 있게 한다.

### 추천 요청 과부하 보호 (#259)

- 기본 API 컨테이너 하나가 파드 하나에 뜬다. `REC_MAX_RECOMMENDATIONS_PER_POD`(기본 64)를 `WEB_CONCURRENCY`(이미지 기본 2)로 나눈 몫만큼 각 프로세스가 동시에 처리한다. 기본값이면 프로세스당 32건이다. 서로 남는 자리를 빌리지 않으므로 요청이 한쪽에 몰리면 전체 상한보다 먼저 거절할 수 있다. 실행 시 별도 `--workers`로 프로세스 수를 바꾸지 말고 `WEB_CONCURRENCY`로 맞춘다.
- 인증한 추천·상세 추천 요청은 본문을 읽기 전부터 응답을 보낼 때까지 같은 한도를 쓴다. 여유가 없으면 Redis·DB·모델·인기 목록을 거치지 않고 내부 API가 HTTP 503과 `Retry-After: 1`, 요청 ID 헤더를 보낸다. 화면 서버의 기존 내부 오류 변환은 502다. 구매 전환 예측·쿠폰·지표 조회에는 이 상한을 적용하지 않는다.
- `REC_MAX_PERSONALIZED_INFLIGHT`(기본 5)는 프로세스마다 개인화와 상세 추천이 함께 사용하는 조회·계산 상한이다. 초과 시 홈은 메모리의 인기 목록으로 대체한다. 상세는 구매 제외를 확인할 수 없으므로 기존 규칙대로 `unavailable`과 빈 목록을 준다. 기존의 명시적 0은 개인화 제한만 해제한다. 전체 상한의 몫은 양수이고 개인화 상한보다 커야 한다.
- `REC_RANK_CONCURRENCY`는 이 중 한 프로세스에서 동시에 실행할 순위 계산 수다. 로컬 Compose는 2 vCPU 시험을 기준으로 1건을 사용한다. 별도 설정 없이 이미지 단독으로 실행하면 기존 4건이다.
- 홈 탐색은 기본으로 꺼져 있다. 격리 시험에서만 Django와 추천 API에 함께 `REC_HOME_EXPLORATION_ENABLED=1`을 설정한다. 공용 발행 전에는 수신 측의 형식 3 처리와 집계 기준을 먼저 확인한다.
- 신상품 후보를 보충하려면 추천 API의 `REC_HOME_NEW_PRODUCTS_FILE`에 읽기 전용 JSON 파일의 컨테이너 내부 경로를 지정한다. 프로세스 기동 시 한 번 읽는다. 파일이 없거나 파싱에 실패하면 기존 집계 기반 탐색만 유지한다. 집계 자체가 없으면 추첨하지 않는다.
- 파일은 실행별로 겹치지 않는 시간순 구간의 배열이다. 모든 시각은 UTC 정수 초이며 구간은 `available_at` 이상 `valid_until` 미만이다. 판매 상태가 바뀌면 구간을 나눈다. 16MiB, 366구간, 구간당 2,000개 이내로 제한한다.
- 입력 예시(모의 자료) `[{"run":"demo","available_at":1573200000,"valid_until":1573200210,"products":[{"product_id":999,"listed_at":1573199910,"published_at":1573199920,"observed_at":1573199960,"active":true,"category":"category-2","brand":"brand-2","price":12.5,"as_of":1573199980,"buyers_7d":3}]}]`
- 등록·공개·관측 순서와 판매 상태를 확인한 자료만 사용한다. 기존 후보 목록 밖 상품에는 분류·브랜드·양수 가격과 해당 시점의 직전 7일 고유 구매자 수가 필요하다. 첫 관측 시각을 공개 시각으로 간주하거나 인기 목록에 없는 상품의 구매자 수를 0으로 채우지 않는다. 초기 시험은 최근 7일 등록, 가격 비율 1.5 이내, 최대 10개 추가, 사전분포 강도 10을 사용한다.
- 홈 개인화 후보가 11개 이상일 때 1~9위는 유지하고 10위부터 마지막 후보까지 톰슨 샘플링으로 한 개를 고른다. 기존 10위가 다시 뽑힌 경우도 포함해 실제 추첨한 카드의 노출과 클릭에만 `schema_version="3"`, `is_exploration=true`를 보낸다. 형식 3의 노출 메시지는 `impression_id=null`이며 클릭 메시지의 `impression_id`에 원래 노출의 `log_id`를 넣는다. 두 메시지 모두 노출 당시의 추천 모델 버전을 사용한다. 일반 카드와 추첨을 건너뛴 경우에는 기존 형식 2를 유지한다.
- 로컬 집계는 재생용 Redis DB 0의 `rec:bandit:exploration:{실행ID}:{모델버전}`에서 읽는다. `run`·`model`이 일치하고 `slot=10`, `cutoff`가 재생 시각 기준 최근 120초 이내인 자료만 쓴다. `items`는 문자열 상품 ID별 [노출 수, 클릭한 노출 수]다. 1배속 시연에서 두 갱신 주기를 허용한 값이다. 실행·모델·Redis 인스턴스·재생 시각이 같은 집계 한 건을 프로세스별로 최대 1초 재사용한다. 조회 중이거나 10ms·64KiB 한도를 넘거나 키가 없거나 집계 형식이 잘못되면 `None`으로 처리해 원래 순위를 유지한다.
- 유효한 집계에 `items={}`가 명시되면 최초 추첨을 위해 선택 함수에 빈 딕셔너리를 그대로 전달한다. 입력 피처나 집계 키가 없을 때 임의로 빈 집계를 만들지 않는다. 최초 추첨에는 빈 집계를 처리하는 ML 선택 함수(PR #331)가 필요하다.
- `REC_REQUEST_TIMEOUT_S`는 API가 요청 처리를 시작한 때부터 센다. 시간이 지나면 기존 대체 처리로 전환하고, 전송에서 대기가 계속되면 자리를 반환한다. 이미 시작한 모델 계산은 실제 종료까지 개인화 자리를 유지한다. 서버 도착 전 대기나 네트워크 왕복 시간은 별도로 측정한다.
- 부하 시험에서는 일반 추천 요청만 보내고 같은 구간에 보낸 전체 건수로 대체·거절 건수를 각각 나눈다. `rec_api_recommendation_rejections_total`은 본문 확인 전에 거절된 모든 추천 경로를 세므로 홈의 독립 인기 요청도 포함할 수 있다. 기존 성공·대체 지표에서는 거절을 제외한다.

### 홈 인기 상품과 추천 API 지표 (#211)

홈은 추천 → 최근 본 상품 → 인기 상품 순서다. 인기 상품은 반영 확인과 독립적으로 바로 요청하며, 해당 요청이 실패하면 인기 줄만 숨긴다. 추천 줄은 반영 확인 뒤 실제 개인화 응답이 온 경우 `추천 상품`이라는 제목으로 표시한다. 대기 한도를 넘겼을 때는 같은 세션 범위의 직전 개인화 목록만 같은 제목으로 복원하며, 첫 방문·세션 없음·저장소 장애·대체 응답에서는 숨긴다. 정상 개인화 응답의 추천 후보가 비어 있어도 서버가 준 최근 본 상품은 별도 줄에 표시한다. 쿠폰 조회는 반영 확인 뒤에만 실행한다. 같은 상품이 양쪽 줄에 있어도 노출 ID를 카드별로 발급하고 클릭을 해당 노출에 연결한다. 홈의 `rec.screen.first_card_visible`은 추천 줄만 측정한다.

홈의 `추천 상품`은 `is_fallback=false`만으로 판단하지 않는다. 반영된 여러 조회·장바구니 행동과 이전 방문 관심 이력으로 기존 후보·피처·선정된 순위를 계산한 뒤, 직접 관심 근거 또는 상품 관계의 양수 기여 근거가 있는 후보만 최대 10개 고른다. 마지막 조회 상품 하나로 제한하지 않으며, 인기·상품 목록 보충만을 근거로 한 항목은 개수 제한 전에 제외한다. 구매 제외와 현재 조회 상품 제외 등 기존 후보 정책은 유지하고, 담은 상품은 구매하지 않았다면 기존 순위 정책에 따라 추천할 수 있다. 응답의 `recommendation_basis=personalized`와 항목별 `personalization_sources`(`session_interest`, `prior_visit_interest`, `cf`)를 화면에서 확인한다. `cf` 항목에는 유효한 `related_product_ids`도 필요하다. 이전의 근거 있는 `product_relations` 응답은 직전 개인화 캐시에서 계속 읽을 수 있지만, 근거 없는 인기 목록은 표시·노출 기록·개인화 캐시에 넣지 않는다.

카테고리 목록은 반영 확인을 기다리지 않고 해당 분류의 인기 목록을 요청하며, 제목을 `지금 인기 있는 상품`으로 유지한다. 서명된 목록 요청은 서버에서도 인기 요청으로 고정하므로 개인화 목록으로 교체되지 않는다. 목록의 반영 확인은 쿠폰 조회에만 사용하고, 카테고리 메뉴 이동 자체는 상품 조회로 간주하지 않는다.

현재 세션 키가 없는 경우에는 처리 위치 반영 여부를 확정할 수 없어 대기를 유지한다. 행동 수신 기록의 600초 보존 만료나 `X-Action-Event-ID`만으로 `no_session`을 판단하지 않는다. 기존 처리 위치·세션 시각으로 확인된 세션 종료에만 해당 응답을 사용하며, 대기 한도 초과로 개인화·쿠폰 권한을 부여하지 않는다.

**이 변경은 화면 이미지와 추천 API 이미지를 같은 버전으로 함께 교체해야 한다.** 새 API만 교체하면 이전 화면 JS가 `recommendation_basis=personalized`를 허용하지 않아 홈 추천을 숨길 수 있다. 두 이미지의 교체가 끝난 뒤 조회 → 홈 추천·최근 본 상품, 담기 → 홈 추천, 구매 → 구매 상품 제외의 세 흐름을 직접 확인하고 결과를 기록한다. API 이미지는 위 `recommendation_model` 추가 빌드 컨텍스트로 같은 체크아웃의 추론 코드를 포함해야 한다.

개인화 근거가 있는 후보가 없으면 정상 빈 응답으로 추천 줄을 숨기며, 최근 본 상품 줄은 유지한다. 이 경우 대체 응답 분자는 늘지 않으며 일반 추천 요청 분모에는 포함된다. 장애 대체·홈 인기 목적 제외 기준은 그대로다. 재생·부하 측정의 기존 순위 결과, 모델·정책 파일 및 입력 코드 해시는 바꾸지 않는다. 화면의 최종 선별 목록은 기존 평가의 상위 10개와 다를 수 있으므로 모델 평가 성능이 개선됐다는 근거로 사용하지 않는다.

뒤로가기에서는 홈 인기 카드와 상품 목록의 직전 인기 카드를 먼저 복원한다. 브라우저 문서 복원과 HTML 재요청을 모두 지원하며, 같은 주소·상품 시각·세션·재생 실행·인증 상태·대기열 세대의 기록만 사용한다. 기록은 실제 응답 수신부터 최대 10분 유효하고 뒤로가기만으로 수명을 늘리지 않는다. 홈 인기의 최신 요청은 매번 독립적으로 실행하며 실패하면 해당 줄을 숨긴다. 같은 카드 응답이면 노드를 유지해 한 방문에서 노출을 중복 기록하지 않는다. 복원된 카드는 새 방문의 노출·클릭에 연결한다. 개인화·최근 본 상품·쿠폰은 확인 전 복원하지 않으며, 상세는 구매 제외를 다시 확인하도록 반영 폴링 없이 즉시 재조회한다.

원본 가격이 0 또는 빈 값인 상품은 상품 목록·상품 수·카테고리 메뉴와 홈 인기 줄에서 제외한다. 음수·비유한 가격도 정상 가격으로 표시하지 않는다. 인기 노출의 `position`은 제외 후 실제 카드 순서인 1부터 매긴다. 개인화 추천과 상세의 ‘다른 고객이 함께 본 상품’은 재생 시각 기준으로 유한한 양수 가격이 있는 후보만 남기고 기존 순서대로 최대 10개를 반환한다. 이번 세션에서 구매한 상품이 인기 줄에 남을 수 있으므로 구매 제외는 추천 줄에서 확인한다.

홈의 독립 인기 줄은 `X-Recommendation-Purpose: home_popular`와 `X-Recommendation-Mode: popular`로 요청한다. 화면 서버는 서명된 홈 화면 문맥을 확인한 뒤 내부 요청의 `request_purpose=home_popular`로 전달한다. API도 홈·인기 모드·웹 출처를 검증하며, 시계 시간 초과나 조기 대체 응답을 포함해 이 용도의 요청은 `rec_api_recommendations_total`과 `rec_api_recommendation_fallbacks_total` 양쪽에서 제외한다. 다른 일반 대체 요청은 계속 집계한다. 노출·클릭 로그의 `is_fallback=true` 의미는 바꾸지 않는다.

대체 응답 비율은 같은 API 대상의 **동일한 최근 5분 증가량**으로 계산한다. 아래 식은 아직 대체 응답 계열이 생기지 않은 경우에만 같은 분모의 0배로 분자를 보충한다. 마지막 조건으로 분모가 양수인 측정만 남겨, 분모가 0이거나 계열 자체가 없으면 빈 결과를 **측정값 없음**으로 표시한다. 패널에서 `NaN`을 받는 경우도 같은 의미로 표시한다. 분모에 `clamp_min(..., 1)`을 쓰거나 최종 결과에 `or vector(0)`을 붙여 0%로 바꾸지 않는다. 환경별 `job` 등 필터를 추가할 때는 모든 항에 동일하게 적용한다.

```promql
(
  (
    sum(increase(rec_api_recommendation_fallbacks_total[5m]))
    or (0 * sum(increase(rec_api_recommendations_total[5m])))
  )
  / sum(increase(rec_api_recommendations_total[5m]))
)
and (sum(increase(rec_api_recommendations_total[5m])) > 0)
```

HTTP 지연 histogram은 홈 인기 요청도 유지한다. 아래 p95는 인기·개인화·상품 상세·오류 응답이 섞인 추천 API 요청 시간이며, 개인화만의 시간이나 화면 종단 지연으로 해석하지 않는다. 지표 라벨은 기존 `endpoint`·`status_class`를 유지한다.

```promql
histogram_quantile(0.95,
  sum by (le) (rate(rec_api_request_duration_seconds_bucket{endpoint="recommendations"}[5m]))
)
```

공용 패널은 별도 적용·확인 대상이다. [모니터링 연결 #273](https://explore-york-mask-involve.trycloudflare.com/team3/browse/MLO01T5R-273/)의 담당자는 조성현 인프라이며, 이 코드 변경만으로 공용 패널 수정이 완료된 것은 아니다.

### 현재 세션을 반영한 추천 (#182)

- #205 단독 Redis 배포에서는 Django의 `REDIS_URL`과 API의 `REC_FEATURE_REDIS_URL`을 VPN 경유 노트북 Redis 주소로 지정하고 `REC_FEATURE_SENTINELS` 등 Sentinel 설정은 비운다. 로컬 Compose도 두 URL을 환경변수로 받는다. 연결/읽기 제한은 `REDIS_CONNECT_TIMEOUT_S`·`REDIS_SOCKET_TIMEOUT_S`, API는 `REC_FEATURE_REDIS_CONNECT_TIMEOUT_S`·`REC_FEATURE_REDIS_SOCKET_TIMEOUT_S`로 각각 기본 1초다. TCP keepalive를 켜며 `REDIS_HEALTH_CHECK_INTERVAL_S`·`REC_FEATURE_REDIS_HEALTH_CHECK_INTERVAL_S` 기본값은 15초다. 각 값은 유한한 양수여야 한다.
- 온라인 피처 읽기 계약 4.1에 따라 대상 DB의 `rec:redis:recovered` Hash는 정확히 `redis_run_id`, UTC `checked_at`, `replay_run_id` 세 필드여야 한다. 현재 `INFO server` 실행 번호 및 재생 실행(DB 0) 또는 빈 실행 값(DB 1)과 다르면 `redis_not_ready` 대체 추천과 반영 확인/쿠폰 `unavailable`을 반환한다. RDB에 남은 이전 실행의 표시는 승인으로 쓰지 않는다. 신규 배포도 [DE 복구 점검](../data-pipeline/data06/REDIS_RECOVERY.md)을 마치기 전 개인화를 시작하지 않는다.
- `REC_REQUEST_TIMEOUT_S`(기본 4.5초) 안에서 Redis 조회를 취소하고 검증된 대체 인기 목록을 사용한다. `app.state.timeout_counts`에 `redis_timeout`, `dependency_timeout`, `deadline`, `redis_not_ready`, `total`을 프로세스별로 누적하며 로그에 `fallback_reason`, `timeout_count`, `reason_count`를 남긴다. Django 시계 조회의 Redis 시간 초과도 내부 요청으로 전달해 집계한다. 연결 거절은 시간 초과로 세지 않는다. 현재 목록의 모든 상품이 제외되면 이미지의 기본 목록에서 제외되지 않은 상품을 다시 찾는다. 기본 목록까지 모두 제외된 경우에만 T-FB-01의 빈 목록 0건을 위해 제외 조건을 완화해 검증된 기본 인기 상품 1개를 반환한다. 현재 보고 있는 상품은 다른 후보가 있으면 계속 피하며, 이 예외 응답은 `fallback_exclusions_relaxed` 로그로 남긴다.
- 실제 개인화에는 `REC_BUNDLE_BUCKET`, `REC_CURRENT_KEY`, `REC_RELATION_DSN`을 함께 지정한다. DB 연결 사용자는 준비된 `rec.item_neighbor`, `rec.recommendation_relation_version`, 과거 시점의 `catalog.product_history`를 읽을 수 있어야 한다. S3 호환 저장소는 기존 자격 증명과 `REC_S3_ENDPOINT_URL`을 사용한다. 모델과 온라인 피처가 준비되기 전에는 기존 대체 추천을 제공한다.
- 추천 재학습이 평가를 통과하면 모델 묶음에 `serving-selection.json`과 그 판정 근거 `ranking-comparison.json`을 함께 등록한다. 기존 manifest의 `checksums`에 두 파일을 넣고 모델·학습 정책·상품 관계 테이블·배포 버전과 판정을 대조한다. 추천 API는 같은 묶음에서 이 파일들을 읽으므로, 새 모델마다 배포 설정을 바꾸지 않는다. `keep_rules`는 규칙 순서, `recommend_hybrid`는 결합 방식이다.
- `current.json`을 기본 5초마다 읽어 새 묶음을 준비한다. 선택 파일·비교 자료·체크섬·모델/정책/상품 관계 테이블 버전 중 하나라도 맞지 않으면 새 묶음을 거부하고 직전 검증 묶음을 유지한다. 정상 새 묶음은 모델과 판정을 함께 교체하며, 진행 중인 요청은 시작 때 고정한 묶음으로 끝난다. `ranking_selection_loaded` 로그의 `source=bundle`, 판정·선택 파일 해시·모델 버전과 응답의 `ranking_mode`로 확인한다.
- 기존 운영 모델처럼 선택 파일이 없는 과거 묶음만 `REC_LEGACY_SELECTION_MODEL_VERSION`에 명시한 배포 버전에서 호환한다. 이 경우에만 기존 `REC_RANKING_SELECTION_FILE`과 `REC_RANKING_SELECTION_SHA256`, 읽기 전용 마운트가 필요하며 모델·정책·상품 관계 테이블 해시 검사는 유지한다. 다른 새 버전은 같은 모델 바이트를 써도 이 경로를 사용할 수 없다. 구형 모델이 복구 대상인 동안 그 파일·ConfigMap·환경값을 보존한다. 새 묶음이 있으면 이 환경값은 사용하지 않는다.
- 최초 반영 순서는 ① 구형 운영 모델의 선택 파일·해시와 `REC_LEGACY_SELECTION_MODEL_VERSION`을 유지한 채 새 API 배포 및 기존 모델 정상 추천 확인 ② 같은 코드의 재학습 이미지 빌드·배포 확인 ③ 재학습 1회 실행이다. 선택 파일을 새 모델용으로 미리 바꾸지 않는다. 실행 ID·새 버전·판정·교체 직후 정상 추천 응답을 남기며, 보류·기존 유지·복구로 끝나면 새 모델 교체 증빙으로 세지 않는다. 게시 후 확인은 API 갱신을 제한 시간 동안 기다린 뒤 실패하면 기존 공통 복구 절차를 따른다.
- 추천 API의 `REC_FEATURE_REDIS_URL`은 DE가 반영한 Redis 주소다. Sentinel이면 `REC_FEATURE_SENTINELS`에 쉼표로 구분한 호스트·포트, `REC_FEATURE_MASTER_NAME`에 마스터 이름을 설정한다. 인증을 사용하는 Sentinel 구성은 컨테이너에 `REC_FEATURE_SENTINEL_PASSWORD`, `REC_FEATURE_REDIS_USER`, `REC_FEATURE_REDIS_PASSWORD`를 필요한 범위에서 제공한다. 재생은 DB 0, 재생 없음은 DB 1을 쓴다. `REC_FEATURE_DEFINITION_VERSION`은 DE 일 배치 정의 버전이며 기본값은 `1`이다. 모델 묶음의 피처 스키마 버전은 해당 묶음에서 읽는다. 재생 없이 시작하는 환경에서는 `REC_FALLBACK_LIVE_RUN_ID`에 실시간 인기 목록을 게시하는 실행 ID를 지정한다. 상품 배치와 게시된 전체 인기 목록의 기준 시각이 다르면 대체 추천을 사용한다.
- 웹 추천 API는 같은 체크아웃의 [DE 공통 읽기 패키지](../data-pipeline/data06/online_features/)를 직접 호출한다. 관심 상품의 기존 JSON 목록과 `zlib-json-v1` 압축 저장을 공통 구현으로 읽고, 웹에는 모델 입력 변환과 복구 확인만 둔다. 손상된 압축 값은 `invalid_session_features` 대체 추천으로 처리한다. 이미지는 공통 읽기 소스를 추가 컨텍스트에서 가져오며, 직접 Python으로 실행할 때는 저장소 루트·`data-pipeline`·`data-pipeline/data06`을 `PYTHONPATH`에 넣고 `web/recommendation_api`에서 시작한다. 웹 패키지보다 `data06` 경로를 앞세우지 않는다. 입력 코드 해시는 Python 3.13 이상에서도 빈 AST 목록을 명시하여 Python 3.12와 같은 형식을 유지한다. 실제 3.12·3.13·3.14에서 같은 11개 입력 소스가 같은 해시를 내는지 검증한다. Dockerfile의 `team_model` 단계에서 복사하는 소스는 고정 커밋 `87246a59`를 사용한다. 추천 API와 호출 규격을 맞추기 위해 `serving_selection.py`, `inference.py`, `exploration.py` 세 파일은 모두 API와 같은 체크아웃의 `ml/rec_model/`에서 가져온다. 수동 빌드에서도 이 폴더를 `recommendation_model` 추가 컨텍스트로 지정하고 세 파일이 모두 있는지 확인한다. 별도 이미지 빌드 작업도 두 추가 컨텍스트를 전달해야 하며, 소스 마운트 없이 빌드 이미지에 새 추론 코드가 들어갔는지 확인한다. `rec:feat:*` 키, 명시적인 `replay_run_id`, 브라우저 세션·구매 이력을 함께 사용한다.
- 웹은 확인한 브라우저 세션과 마지막 행동의 Kafka 위치, 요청의 기준 시각을 전달한다. API는 그 위치까지 반영된 세션에서 조회·담기·구매 순서와 회원·브라우저의 최근 30일 구매 상품을 읽는다. 같은 모델 묶음의 관계표와 18개 피처로 순위를 계산하고, 행동이 대기 중이거나 리비전을 확인할 수 없으면 대체 추천을 반환한다.
- DE dev `ad0e6962`는 v1·v2 행동을 수용한다. 배포된 DE 버전에서 웹이 보낸 조회·담기·구매가 같은 Redis에 반영되는지는 팀 환경에서 확인한다. [DE 정제 입력](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/ad0e6962ee071695dcdaeb407ed184aeba5dc7a2/data-pipeline/data06/refined.py)

### 구매 전환 예측과 다음 화면 (#183)

Plane MLO01T5R-226의 네 확률 경계·세션당 1회 표시 검증 결과와 재현 절차는 [쿠폰 화면 완료 검증](COUPON_ACCEPTANCE.md)에 기록한다.

#### 보유 쿠폰 조회와 구매 금액

- 기존 화면 반영 확인과 서명 검사를 통과한 `POST /api/screen/coupon/`만 새 쿠폰을 안내한다. 기존 예측 API의 세션별 예약과 표시 기록을 유지한다. 새로 안내할 때만 `prediction_id`를 돌려준다. 장바구니에서 새로 발급하면 `percent`와 ISO 8601 `expires_at`도 돌려준다.
- 장바구니 GET은 서버가 인증한 계정 또는 비로그인 브라우저 쿠키와 현재 재생 실행으로 보유 쿠폰을 읽는다. 세션이 바뀌거나 구매 확률이 바뀌어도 유효한 쿠폰을 유지한다. 자동 로그인 만료 시 다른 계정의 쿠폰은 보여주지 않는다. 계정과 브라우저의 이력을 합치지 않는다.
- 발급 시각 이상, 만료 시각 미만에만 유효하다. 서버 재생 시각을 쓰고 실제 시각 모드에서는 서버 UTC를 쓴다. 로컬 기본값은 `STORE_COUPON_PERCENT=10`, `STORE_COUPON_HOURS=24`이며 발급 시 조건을 고정한다. 만료와 구매 시 장바구니를 다시 열면 사용 가능한 쿠폰에서 빠진다.
- 구매 예약 시점의 상품과 시각으로 계산한다. 상품 합계에 할인율을 한 번 적용하고 센트 단위로 반올림한다. 주문 번호와 장바구니로 재시도를 식별하고 구매 행동과 할인 주문을 같은 웹 DB 트랜잭션에 저장한다. 할인은 서버에서 계산하며 원본 행동 가격을 변경하지 않는다.
- 신규 웹 DB 마이그레이션 `0009_coupon_wallet`으로 두 표를 생성한다. `web.coupon_grant.prediction_id`로 예측의 예약·표시 기록과 연결하고 `web.checkout_amount.coupon_id`로 사용 주문을 연결한다. `store.coupon_wallet.summary(run)`은 발급 세션별 발급 수, 사용 주문 수, 사용 주문 합계를 반환한다. 예측 DB와 웹 DB가 분리돼 있으면 예측 ID로 내보낸 뒤 대조한다.


- #205 행동·노출·클릭 전송 실패는 `503`과 `Retry-After: 1`을 유지한다. 브라우저는 단일 탭/세션에서 최대 200건·10분 동안 원래 ID로 재전송하며 `Deskroom.behavior.queueState()`와 `Deskroom.screenRecommendations.feedbackState()`로 `dropped_overflow`, `dropped_expired`, 합계 `dropped`, `rejected`를 조회한다. 노출·클릭은 `deskroom.feedback.v1.<session>` 키로 세션 저장소에 먼저 저장하고 노출 ACK 뒤 클릭을 보낸다. 저장소가 금지되거나 가득 차면 현재 페이지의 메모리 재시도만 가능하다. 멀티탭 리더 승계 등은 #224 범위다.
- 피드백 서버는 동일 `log_id`의 원본과 ACK를 `rec:feedback:delivery:<session>:<log_id>`에 10분 보관해 HTTP 응답 유실 뒤 재전송을 중복 발행하지 않는다. Kafka 기록 직후 Redis ACK 보관까지 실패하는 경계에는 물리 중복 가능성이 남으므로 하류의 `log_id` 중복 제거는 계속 필요하다.
- 추천 API 컨테이너에 DB 설계 4.3·A.3의 `conversion.prediction`을 읽고 저장할 `rec_api` 연결 주소를 `CONVERSION_DATABASE_DSN`으로 제공한다. `conversion.prediction` 테이블과 세션당 쿠폰 1회 제한 고유 색인(`predictions_one_coupon_per_session`) 및 중복 방지 제약(`predictions_one_per_event`) 생성 SQL은 [`web/recommendation_api/sql/conversion_predictions.sql`](recommendation_api/sql/conversion_predictions.sql)에 있으며, `CONVERSION_DATABASE_DSN`이 가리키는 예측 PostgreSQL DB(PostgreSQL 15 이상, `NULLS NOT DISTINCT` 지원)에 웹·추천 API 기동 전 별도 마이그레이션/DB 초기화 단계에서 적용한다.
- **구매 전환 예측 모델 객체 저장소 자동 교체 (#232, `4주-인프라-04` `#233` 인계):** 배포 환경에서는 공유 볼륨(`CONVERSION_MODEL_DIR`) 대신 아래 세 환경변수로 객체 저장소(RustFS/S3)의 `current.json`을 읽고 5초(`CONVERSION_BUNDLE_REFRESH_SECONDS`)마다 확인해 재시작 없이 새 모델로 자동 교체한다.

| 항목 | 환경변수 이름 | 기본값 / 폴백 규칙 | 설명 |
| --- | --- | --- | --- |
| **버킷** | `CONVERSION_BUNDLE_BUCKET` | 미설정 시 `REC_BUNDLE_BUCKET` 사용 | 구매 전환 모델 묶음이 저장된 S3/RustFS 버킷 이름 (배포 파일에 명시 권장) |
| **현재 버전 파일 위치** | `CONVERSION_CURRENT_KEY` | 없음 (설정 시 S3 자동 교체 모드 활성) | 재학습/등록이 갱신하는 `current.json` S3 오브젝트 키 (예: `.../conversion_model/current.json`) |
| **객체 저장소 주소** | `CONVERSION_S3_ENDPOINT_URL` | 미설정 시 `REC_S3_ENDPOINT_URL` 사용 | S3 호환 객체 저장소 엔드포인트 URL |
| *(보조) 갱신 주기* | `CONVERSION_BUNDLE_REFRESH_SECONDS` | `5` (초) | 추천 API `REC_BUNDLE_REFRESH_SECONDS`와 동일 |

  - `CONVERSION_CURRENT_KEY`가 설정되면 공유 저장 공간(`CONVERSION_MODEL_DIR`)을 읽지 않고 객체 저장소에서 `current.json`의 `mlflow_model == "rec_conversion"`, 배포 버전, `bundle_key`(`purchase.json`) SHA-256, 입력·쿠폰 설정을 검증한 뒤 교체한다. (`CONVERSION_CURRENT_KEY` 없이 `CONVERSION_BUNDLE_BUCKET` 또는 `CONVERSION_S3_ENDPOINT_URL`만 설정되거나, `CONVERSION_CURRENT_KEY`가 있는데 실효 버킷이 없으면 기동 시 즉시 오류로 실패한다.)
  - 새 버전을 받거나 해시·설정 검증에 실패하면 `bundle_refresh_failed` 경고를 남기고 **직전 유효 모델로 계속 응답**한다. 진행 중이던 요청은 요청 시작 시 고정한 모델 참조로 계산을 마친다.
  - `CONVERSION_CURRENT_KEY`와 구매 전환 S3 설정이 모두 비어 있는 로컬/기존 시험 환경에서만 `CONVERSION_MODEL_DIR`(`/models/conversion`, `CONVERSION_MODEL_SOURCE` 마운트)의 `current.json`+`purchase.json` 또는 기존 `receipt.json`+`logistic.json` 인계를 읽는다.
- 처리 작업이 공통 내부 토큰으로 `POST /internal/conversion-predictions`를 호출한다. v2 메시지와 기존 DE v1의 UTC 시각 필드 네 개를 받는다. 응답은 최초 예측 ID·확률·모델 버전·피처 리비전을 담는다. 같은 행동의 재전송은 저장된 결과를 재사용한다. 식별할 수 없는 요청은 422, 모델이나 DB를 사용할 수 없는 새 요청은 503으로 응답한다.
- API에도 `KAFKA_BOOTSTRAP_SERVERS`를 제공한다. 일반 예측은 DB 커밋 후 `rec_feedback`의 ACK를 받고 `published_at`을 기록해야 성공한다. 발행기가 없으면 경고와 503을 반환하며 저장 행은 복구를 위해 유지한다. API의 복구 작업은 5초 이상 지난 미발행 행을 한 회차 최대 20개씩 재발행하고 1초 뒤 재확인한다. 여러 프로세스는 `FOR UPDATE SKIP LOCKED`로 행을 나누며, ACK 후 표시 전에 종료되면 같은 키·본문·예측 ID가 재발행될 수 있다. 후단 중복 제거는 계속 필요하다.
- 홈·목록·장바구니는 `GET /api/screen/reflection/`으로 화면을 열기 전까지 보낸 행동의 Kafka 위치를 확인한다. `REFLECTION_POLL_INTERVAL_MS` 기본값은 300, `REFLECTION_TIMEOUT_MS` 기본값은 10000이다. 홈·목록은 추천을 표시하고, 장바구니는 쿠폰만 확인한다. 반영 확인 때 발급한 확인서와 같은 브라우저의 CSRF 토큰으로 `POST /api/screen/coupon/`을 호출한다. 구매 표시를 읽지 못하면 쿠폰 조회를 생략한다. 구매 위치는 실행별로 보관해 내부 API에 `last_purchase_position`으로 전달하고, 해당 위치까지 처리한 현재 세션의 명시적인 `purchased=0`을 확인한다. 보관용 TTL만으로 새 세션의 쿠폰을 차단하지 않는다. Django의 쿠폰 호출 기한은 `REC_REQUEST_TIMEOUT_S + 1`초(기본 5.5초)로 API 처리 한도 4.5초보다 길게 둔다. API는 쿠폰 확정 직전 연결 단절을 다시 확인하고, 단절이면 트랜잭션을 취소한다. 커밋 뒤 응답 손실까지 쿠폰 수신을 보장하는 확인 응답 방식은 아니다.
- 브라우저 성능 항목 `rec.screen.first_recommendation_response`는 추천 JSON을 받은 때, `rec.screen.first_card_visible`은 보이는 탭의 화면 안에 카드가 들어온 때를 기록한다. 새 문서는 탐색 시작 시각, 복원한 문서는 복원 시각이 기준이다. 두 항목의 `detail.request_id`로 추천 API 응답과 대조할 수 있다.

- 실제 서빙 중인 버전은 공통 내부 Bearer 토큰으로 `GET /internal/model-version/rec_model` 또는 `/internal/model-version/conversion_model`을 조회한다. 모델 미로드는 503이며 저장소 포인터로 로드 상태를 대신 보고하지 않는다. 추천은 `rec_model_version`·`bundle_sha256`, 정식 예측은 `conversion_model_version`·`model_sha256`·`bundle_sha256`을 반환한다. 이전 receipt/logistic 모드만 묶음 해시가 null이며 묶음 배포 확인 통과로 취급하지 않는다. 재학습 `mlops/retraining_dag.py`는 `MODEL_VERSION_API`와 `MODEL_VERSION_TOKEN_FILE`(기본 `/run/secrets/recommendation_token`)을 사용해 같은 토큰을 전달하며 리다이렉트를 따라가지 않는다.

### 장바구니 금액과 재생 종료 기준

- 장바구니 응답은 기존 `items`와 함께 `line_details`에 상품별 단가·소계·가격 단위·표시명을 담는다. 화면은 총액과 같은 스냅샷의 행 금액을 사용하며 가격 0과 가격 미확인(`null`)을 구분한다. 명시적인 `?at=` 조회는 장바구니 갱신에도 유지하고, 일반 화면은 재생 시계의 현재 시각을 사용한다.
- `replay_request_generator.py --stop-at-end`는 최초 파티션 배정에서 확인한 각 파티션의 끝 위치까지 읽고 종료한다. 잠깐 메시지가 없다는 이유로 완료하지 않으며, 이후 유입은 다음 실행에서 읽는다. 같은 파티션 집합의 재배정은 처리 위치를 이어 가고, 집합 변경이나 미완료 중단은 오류로 종료한다. 이 옵션이 없으면 기존 연속 소비 경로를 사용한다.
- 재생 요청의 반영 확인에는 메시지 본문의 원본 행동 위치(`behavior_partition`·`behavior_offset`, 이전 형식은 `origin_partition`·`origin_offset`)를 사용한다. 정제 토픽의 소비 위치로 대신하지 않는다.

### PostgreSQL 자동 전환 대응 (#204)

- Django의 `POSTGRES_HOST`·`POSTGRES_PORT`, FastAPI의 `REC_RELATION_DSN`·`CONVERSION_DATABASE_DSN`에 인프라가 제공한 동일 HAProxy 쓰기 주소를 설정한다. 서버별 직접 주소 목록으로 바꾸지 않는다.
- Django 연결 기본값은 `POSTGRES_CONNECT_TIMEOUT=3`초, `POSTGRES_TARGET_SESSION_ATTRS=read-write`, TCP keepalive `POSTGRES_KEEPALIVES_IDLE=15`·`POSTGRES_KEEPALIVES_INTERVAL=5`초·`POSTGRES_KEEPALIVES_COUNT=3`회다. 예측 풀은 DSN과 관계없이 `read-write`를 적용한다. 두 비동기 풀은 대여 전 연결 검사, `max_idle=60`, `reconnect_timeout=10`을 적용하고 일시 시작 장애 후에도 같은 풀로 다시 연결한다.
- 장바구니 변경·구매 준비/확정·처리 작업, 예측 저장·발행 확인·쿠폰 확정은 트랜잭션 밖에서 최대 3회 추가 시도한다(대기 0.2·0.5·1초, 총 4회). 연결 오류와 SQLSTATE `25006`, `57P01`/`57P02`/`57P03`, `08xxx`만 재시도하며, 읽기 전용으로 바뀐 기존 연결도 폐기한다. 권한·문법·고유 제약 오류와 쿼리 시간 초과는 자동 반복하지 않는다.
- Django 재시도/SQL 예산 `POSTGRES_RETRY_TIMEOUT_S`는 기본 5초이고 구매는 기존 요청의 남은 2초 예산을 공유한다. 예측 저장·발행 확인은 하나의 5초 예산, 쿠폰은 `REC_REQUEST_TIMEOUT_S` 예산을 공유한다. Django의 동기 연결·COMMIT 소켓 대기는 별도이며, 이 예산을 전체 네트워크 실행시간의 강제 상한으로 해석하지 않는다. 구매 HTTP 대기는 기존 작업 실행기에서 제한한다.
- 같은 `event_id` 재시도는 기존 행동·예측 결과를 재사용한다. 커밋 후 응답 단절에도 장바구니 수량과 구매 차감은 한 번만 반영한다. 쿠폰은 한 번만 확정하며, 커밋 응답 유실 시 `prediction_id=null`일 수 있다. 소유권 키 없는 재노출로 계약을 바꾸지 않는다.
- 격리 PostgreSQL 시험: 기존 마이그레이션을 적용한 두 임시 DB를 준비하고 `PG_FAILOVER_HOST_A/B`, Django DB 환경변수, 전용 `REDIS_URL`을 설정한 뒤 `web/`에서 `DJANGO_SETTINGS_MODULE=cartsite.settings python -m unittest -v store.test_pg_failover`를 실행한다. API는 `CONVERSION_TEST_DSN`과 같은 두 호스트를 설정하고 저장소 루트·`data-pipeline`·`data-pipeline/data06`·`web`·`web/recommendation_api`를 `PYTHONPATH`에 넣어 `python -m unittest -v test_conversion_pg_failover`를 실행한다. 두 DB의 프록시 절체 시험은 클라이언트 재접속 검증이며 데이터 복제·Patroni 승격 검증을 대신하지 않는다.

### 로컬 마무리와 인프라 배포 인계 (2026-12-02)

- 웹 이미지는 PC3의 Django·장바구니 워커, API 이미지는 PC2의 추천·구매 확률 API에 사용한다. 인프라 담당이 실제 포트·네트워크·비밀 설정과 기동을 적용한다. 두 이미지의 내부 포트는 8000이며 웹은 Gunicorn, API는 Uvicorn을 기본 실행한다.
- 운영 웹의 migrate는 이미지 CMD에 포함하지 않는다. 인프라 배포 절차에서 Django 마이그레이션을 별도 실행한 뒤 웹을 시작한다. 예측 테이블·쿠폰 제약·rec_api 권한은 팀 DB 설계의 배포 절차를 따른다.
- 웹과 API, 재학습 작업에 같은 내부 토큰을 파일로 제공한다. 토큰 내용은 소스·이미지·인계 묶음에 넣지 않는다. API의 DB·Kafka·피처 Redis/Sentinel·추천 S3 설정은 위 항목을 적용하고, 대체 목록은 DE가 실제 게시한 manifest와 읽기 권한을 맞춘다.
- 정식 예측 기준은 conversion-2026.12.02-1, 묶음 SHA e6d348dc36da8ee6cadac998034378025c4f2efc5ee816fc6dd36220bc9aacc3이다. 모델 디렉터리는 원본 두 파일을 함께 교체하고 API를 다시 기동한 후 내부 버전 응답으로 확인한다. 현재 로더는 메모리에 로드한 모델을 유지한다.
- 배포 소스는 승인된 PR 커밋으로 고정하고 이미지 ID·파일 해시와 함께 인계한다. 이전 로컬 이미지 태그만으로 이후 리뷰 수정의 포함을 판단하지 않는다. PR #150은 Plane #181~#183을 다루며, Plane #184의 공식 r2 기본 목록·로더 수정은 이 PR을 기반으로 한 별도 PR, Plane #185의 재생 요청 생성기는 별도 작업이다.
- 로컬 신규 테스트 범위는 가격/시각 6개, 공유 조회 취소 3개, 학습·서빙 입력 비교 4개, 정식 모델 묶음 7개, 재학습 인증 4개다. 입력 비교는 고정 ML 코드와 합성 사례의 100×18 행렬 3개이며 전체 학습 데이터·팀 환경 결과로 확대하지 않는다.
- 복원 변경은 PostgreSQL 18 별도 연결의 잠금 검증 5개와 Redis 8.2의 복원·EXEC 전 실패·응답 유실 검증 3개를 통과했다. 기존 모의 복원 시험 1개는 실제 DB/Redis 시험으로 옮겼다. 배포 때는 잠금이 없는 구버전 워커를 먼저 모두 종료한다.
- 배포 후 팀 확인은 #181~#184의 실제 파이프라인·목록 연결과 기능, 12월 4일 혼합 부하·전체 경로, 12월 7일 VPN·오전 예측 API 측정이다. 추천 100ms 가안은 12월 9일 전에 확정한다.

## 예측 요청 처리 작업 (#198)

끝 위치 조회는 구독·poll을 하지 않는 별도 Kafka Consumer와 전용 스레드에서 수행한다. 메인 소비 루프는 스냅샷만 읽으므로 조회 지연이 HTTP 작업 회수·배분이나 Kafka poll을 막지 않는다. 조회 제한은 기본 2초이며 `CONVERSION_WORKER_WATERMARK_TIMEOUT_SECONDS` 또는 `--watermark-timeout-seconds`로 설정한다. 실패한 조회는 해당 파티션의 `lag_available=0`으로 표시한다. 성공 결과도 `max(5초, 파티션 수 × (조회 제한 + max(0.2초, 1초 / 파티션 수)) + 1초)`보다 오래되면 측정 불가로 표시한다. 재할당 전 결과는 버리고, 미완료 위치가 보관 범위보다 오래되면 기존대로 종료한다. `ConversionRequestWorker`에 consumer mock만 주입하는 기존 호출은 동기 조회 시험 경로를 유지하며, 실행 진입점은 항상 별도 조회 Consumer를 전달한다.

`recommendation_api/conversion_request_worker.py`는 `rec_conversion_request`를 읽어 내부 인증으로 구매 전환 예측 API를 호출하는 별도 프로세스다. Redis나 모델을 직접 읽지 않는다. 기본 동시 HTTP 요청은 8개, 전체 미완료·미커밋 기록은 256개, 파티션별 기록은 64개로 제한하며, 각 HTTP 작업 스레드는 Keep-Alive 연결을 재사용하고 끊어지면 1회 재연결한다. 한도가 차면 해당 소비를 일시정지하되 Kafka poll은 계속한다. 동시 요청 수·버퍼 상한·커밋 간격은 `CONVERSION_WORKER_CONCURRENCY`, `CONVERSION_WORKER_MAX_BUFFERED`, `CONVERSION_WORKER_MAX_PARTITION_BUFFERED`, `CONVERSION_WORKER_COMMIT_INTERVAL_SECONDS`(그 외 토픽·그룹·API 타임아웃도 `CONVERSION_WORKER_*` 선택 환경변수 지원) 또는 CLI 인자로 API·DB 풀의 실제 처리량에 맞게 조정한다.

```sh
python conversion_request_worker.py --bootstrap-servers <Kafka 접속 주소> --api-url http://<API 주소>:8000/internal/conversion-predictions --token-file /run/secrets/recommendation_token
```

기존 Compose 실행에 `--profile conversion`을 지정하면 `conversion-request-worker` 서비스를 함께 기동한다. 기본 실행에는 포함하지 않는다. API 이미지에 같은 파일을 포함하되 별도 프로세스·컨테이너로 실행한다. 실제 인증 파일의 내용은 명령행·로그에 넣지 않는다. 입력/실패 토픽은 인프라가 미리 준비하고 소비/발행 권한을 제공한다. 작업은 토픽을 자동 생성하지 않는다.

- 기본 토픽은 `rec_conversion_request`, 실패 토픽은 `rec_conversion_request_failed`, 소비 그룹은 `rec_conversion_request`다. `--topic`, `--failed-topic`, `--group-id`로 지정할 수 있다. 재시작 때 소비 그룹을 유지하고, 다른 재생을 처음부터 읽겠다는 이유로 운영 그룹의 위치를 초기화하지 않는다.
- 자동 커밋·자동 위치 저장을 모두 끈다. API의 저장 성공 응답 또는 실패 토픽의 Kafka 쓰기 확인을 받은 요청만 완료한다. 파티션에서 앞 요청이 모두 완료된 위치의 다음 오프셋을 명시적으로 기록하고, 동기 커밋 결과의 파티션별 오류도 확인한다. 요청의 `feature_revision`은 해석·변경하지 않는다.
- HTTP 200의 `ok`·`invalid_input`과 예측 ID를 확인한다. API는 `X-Conversion-Input-Conflict: true/false` 응답 헤더로 원래 저장 내용과의 충돌 여부를 알려 준다. 헤더가 없는 API 응답은 완료하지 않고 재시도하므로 API와 처리 작업을 같은 버전으로 배포한다. 같은 요청 재시도 때 본문 바이트·요청 추적 ID를 유지한다.
- 잘못된 JSON과 예측 API가 본문·식별자 오류로 확정한 422만 실패 토픽으로 보낸다. 다른 422는 설정·계약 오류로 재시도한다. 실패 메시지 값은 원문 바이트, 키는 `원본 토픽:파티션:오프셋`이다. 원본 위치·메시지 키·실패 사유·HTTP 상태·실패 시각은 Kafka 헤더에 남긴다. 원본 값이 null이면 빈 바이트와 `source_value_is_null=true` 헤더로 보존한다. 실패 토픽 쓰기가 확인되지 않으면 원본 위치도 기록하지 않는다. ACK 후 위치 기록 전에 종료되면 같은 실패 기록이 다시 갈 수 있어 복구 도구는 이 키로 중복을 구분한다.
- DB·VPN·API·모델 장애는 같은 원문으로 재시도한다. 재시도 간격은 기본 0.5초에서 최대 30초까지 늘린다. 인증·주소 오류(401/403/404/405)는 입력 오류로 버리지 않고 오류 로그·지표를 남긴다. 저장된 `invalid_input`은 완료이며, 모델 묶음 없음은 재시도다.
- 종료 신호에는 새 소비를 멈추고 기본 10초 동안 진행 중인 처리를 마무리한다. 10초는 완료를 기다리는 처리 루프의 한도이며 실행 중 HTTP 소켓 작업의 종료 대기는 추가될 수 있다. HTTP 타임아웃은 소켓 유휴 제한이다. Compose는 30초 뒤 남은 프로세스를 강제 종료하며, 그 경우에도 미완료·미커밋 요청은 Kafka에서 다시 읽는다. 파티션을 반납할 때 완료 위치만 기록하고, 소유권을 이미 잃은 경우에는 기록하지 않는다. 이전 소유권에서 시작한 HTTP/실패 토픽 응답은 새 소유권의 완료 상태에 합치지 않는다.
- 최초 그룹은 남아 있는 가장 이른 위치에서 시작한다. 기존 처리 위치가 Kafka 보관 범위 밖이면 자동으로 건너뛰지 않고 종료해 복구를 요구한다. 보관 시간과 파티션별 `retention.bytes`는 예상 장애 시간+밀림 해소 시간보다 넉넉해야 한다. 실패 토픽은 원문 보존을 위해 `cleanup.policy=delete`로 준비하고, 최대 메시지 크기는 입력 토픽의 최대 크기에 실패 헤더가 더해지는 크기를 수용해야 한다.

### 처리 지표와 알림 연결

기본 `127.0.0.1:9108/metrics`에서 Prometheus 텍스트를 제공한다. Compose에서는 컨테이너 내부 `0.0.0.0:9108`에만 열며 호스트 포트는 공개하지 않는다. 작업 인스턴스는 수집 대상의 레이블로 구분한다. 사용자·세션·행동 ID를 지표 레이블로 사용하지 않는다.

| 지표 (`rec_conversion_request_` 접두사) | 뜻 |
|---|---|
| `lag{partition}` / `lag_available{partition}` | Kafka 끝 위치−기록한 다음 위치. 실행 중·재시도·완료했지만 앞 요청을 기다리는 기록을 포함한다. 조회 실패 시 available=0이며 기존 lag를 최신값으로 해석하지 않는다. |
| `buffered{partition}` / `oldest_pending_seconds{partition}` / `in_flight` | 메모리의 미커밋 기록 수, 읽은 뒤 미완료인 가장 오래된 요청의 경과 시간, 실행 중 HTTP 수. oldest는 아직 읽지 않은 토픽 전체의 최고 대기 시간이 아니다. |
| `stored_total` / `invalid_input_total` | 저장 확인한 전달 횟수와 그중 invalid_input. DB의 고유 예측 행 수와 구분한다. |
| `retries_total` / `failed_publish_errors_total` / `commit_errors_total` | API 재시도·실패 토픽 발행 오류·처리 위치 기록 오류 횟수 |
| `failed_total` / `input_conflicts_total` / `configuration_errors_total` | 실패 토픽 쓰기 확인·내용 충돌·인증/주소 설정 오류 횟수 |

실패 요청·내용 충돌은 발생 즉시 오류 로그를 남긴다. 기존 누적 카운터와 함께 `rec_conversion_request_last_failure_timestamp_seconds`, `rec_conversion_request_last_input_conflict_timestamp_seconds`에 마지막 확인 시각(UTC Unix 초, 발생 전 0)을 노출한다. 실패 요청 시각은 실패 토픽의 쓰기 확인 뒤에, 내용 충돌 시각은 API의 저장 응답에서 충돌을 확인한 뒤에 갱신한다. 알림은 최근 5분의 시각 최댓값이 0보다 크고 현재 평가 시각과의 차이가 300초 미만일 때 발생한다. 첫 수집 전에 발생한 오류도 이 5분 안에 수집하면 감지하고, 이미 수집한 오류는 처리 작업이 재시작돼도 남은 시간 동안 유지한다. 새 오류 없이 5분이 지나면 자동 해제되며, 이는 원인 해결을 뜻하지는 않는다. 최초 수집 전에 프로세스가 종료되면 메모리 지표로 그 오류를 보존할 수 없다. 수집 이력을 보존하고 설정 오류 및 지속되는 소비 밀림도 함께 감시한다. 처리 작업 이미지와 알림 규칙은 함께 적용한다. 이 코드 변경이 공용 Prometheus/알림 설정을 자동 변경하지는 않는다.
검증한 규칙 파일은 [monitoring/conversion-request-alerts.yml](monitoring/conversion-request-alerts.yml)이다. 배포 Prometheus의 `rule_files`에 이 파일을 추가하고, 위 처리 작업의 `/metrics`를 수집 대상으로 연결한다. 알림 전달 대상은 기존 환경의 Alertmanager 설정을 사용한다. 로컬 검증에서는 실제 Prometheus의 `/api/v2/alerts` 전달을 시험용 수신처에서 확인했으며, 공용 알림 수신처를 변경하거나 팀원에게 메시지를 보내지는 않았다.

검증은 API 지연·중단 중 Redis 반영(T-LAT-02), 저장 후 응답 유실·재시작, 앞 요청 실패/뒤 성공, 실패 토픽 ACK 장애, DB/VPN 복구, 순간 약 470건/초 유입 뒤 누락과 밀림 해소를 분리해 기록한다. T-LAT-09는 예측 요청의 Kafka 브로커 기록 시각부터 해당 요청의 예측 API 호출 시작까지이며, API 응답 시간이나 밀림 해소 시간과 별도로 측정한다. HTTP 지연 격리는 Kafka 요청 토픽 자체의 장애까지 격리한다는 의미가 아니다.

## 구매 예측·재생 복구 경계

- 저장된 예측의 재요청은 모델을 다시 읽거나 계산하지 않고 원래 결과를 반환한다. 새 예측은 처음 확보한 모델을 DB 재시도 동안 유지하며, 본문 읽기부터 저장·발행까지 같은 요청 기한을 사용한다.
- 피드백 복구는 실패한 행을 삭제하거나 발행 완료로 표시하지 않는다. 순회 시작 시각을 고정하고 배치 사이의 위치를 보존하여, 실패한 오래된 행과 뒤의 정상 행을 모두 재시도한다. Kafka 확인 뒤 DB 표시 전에 장애가 나면 같은 로그 ID로 다시 발행될 수 있다.
- 재생 결과의 Kafka 버퍼 대기는 기본 3초로 제한하고 기록·종료 I/O를 이벤트 루프 밖에서 수행한다. 종료 때 모든 요청과 진행 중 기록을 정리한 뒤 파일·Kafka 출력을 닫는다. 이미 끝난 작업의 예외도 성공으로 숨기지 않는다.


## 시연 상품 표시와 상품 카테고리 아이콘

상품 표시명은 `catalog.product_display_names(product_id, display_name)`을 화면 표시 단계에서 배치 조회한다. 테이블·열 또는 SELECT 권한이 준비되지 않은 환경에서는 기존 카탈로그 표시명을 사용한다. 표시명과 한국어·추정 상품 카테고리는 행동 메시지와 추천 입력을 변경하지 않는다.

한국어 표시는 `store/data/category_ko.csv`(135개), `category_id_guess_ko.csv`(139개), `기타` 순서다. 아이콘은 `store/data/category_icons.csv`의 136규칙(정식 코드 135개 + `*` 공통 1개)만 참조한다. 추정 상품 카테고리와 기타는 공통 아이콘을 사용한다. 이 CSV가 PM 공유 폴더에 전달할 대응표 원본이며, 공유 폴더에는 별도 승인 후 복사한다.

상단·전체·옆면 카테고리 메뉴는 이 대응표의 이름을 사용하되, 현재 재생 시각 또는 명시한 `?at=`의 카탈로그에 상품이 있는 분류만 연결한다. 표시명 표와 카테고리 대응표 자체는 상품 목록을 채우는 데이터가 아니다. 브랜드·가격 필터로 검색 결과가 0개가 되어도 메뉴는 같은 시점의 전체 카탈로그를 기준으로 유지한다. 카탈로그를 읽을 수 없는 오류 화면과 영수증에는 확인되지 않은 분류 대신 기존 `상품 목록` 링크를 남긴다.

정적 SVG 73개는 [Tabler Icons](https://github.com/tabler/tabler-icons/tree/ee6275cfcf4b3b656d5615ec1f0916053fe626a5), 커밋 `ee6275cfcf4b3b656d5615ec1f0916053fe626a5`에서 선별했다. MIT License, Copyright (c) 2020–2026 Paweł Kuna. 라이선스 원문은 `static/category-icons/LICENSE`에 포함한다. 외부 CDN·브랜드 로고·실제 상품 사진을 사용하지 않는다.

상품 상세 추천은 서명된 현재 상품 ID로 `/internal/recommendations/detail`을 호출한다. 조회 행동의 세션 반영 확인을 기다리지 않고 현재 운영 버전의 상품 관계 테이블 이웃을 읽는다. 구매 확인 값과 브라우저·사용자 구매 이력을 검사하며, 이웃이 없는 경우에만 대체 추천을 허용한다. 의존 서비스 오류 또는 구매 이력 미확인 시에는 빈 목록과 이용 불가 상태를 반환하고, 구매 제외를 완화하지 않는다.

#### 구매 완료 화면의 연관 상품 요청

영수증이 있는 `/store/complete/<checkout_id>/` 화면에서 `GET /api/recommendations/`를 호출한다. 구매 위치가 아직 반영되지 않아 `action_not_applied`와 빈 목록이 오면 같은 서명으로 다시 조회한다. 화면의 반영 확인 간격과 제한 시간(기본 300ms·10초)을 적용한다. 화면을 떠나거나 다른 결과를 받으면 재시도를 멈춘다. 상품 상세와 같은 `X-Recommendation-Context`와 `X-Action-Checkpoint` 헤더를 사용한다. 화면 서버는 영수증 첫 상품을 기준 상품(`current_product_id`)으로, 주문에 포함된 모든 상품을 제외 목록(`excluded_ids`)으로 서명한다. 다른 브라우저에서는 이 서명을 쓸 수 없다.

화면 서버는 `/internal/recommendations/detail`로 요청을 전달한다. 실시간 조회에서는 최근 30일 구매 기록도 제외 목록에 합친다. Redis 반영 전에도 주문에 든 상품은 추천 ID와 카드에서 제외한다. 대체 인기 목록에도 같은 제외 규칙을 적용하고 인기 목록임을 표시한다. 표시할 상품이 없으면 추천 칸을 숨긴다. 추천 조회에 실패해도 영수증은 그대로 볼 수 있다.

### 홈 개인 추천 표시 시간 측정 (NFR-02)

Playwright와 Chrome이 있는 시험 PC에서 웹 루트 주소, 방문 수, 서로 다른 상품 ID 3개, 결과 파일을 지정한다.
실제 서비스에서는 조회와 피드백이 기록되므로 합의한 시험 시간에 실행한다.

~~~sh
node monitoring/home_visit.cjs "$STORE_ORIGIN" 30 1004741,1004739,1005160 visits.json
~~~

방문마다 새 브라우저 컨텍스트를 사용한다. 세 번째 조회의 발행 확인 응답을 받으면 Redis 반영을 기다리지 않고 /store/home/으로 이동한다.
기본은 배포된 스크립트다. 배포 전 확인 시 HOME_PROBE_LOCAL_JS=1을 지정하면 시험 브라우저에서만 화면 측정 스크립트를 로컬 파일로 바꾼다.
이 경우 결과의 local_js가 true이며 배포본 검증과 구분한다.

- rec.home.entry, reflection, response, visible은 같은 visit_id를 쓴다. 일반 탐색의 UTC 시각은 time_origin_ms + 각 ms이다.
- 세 번째 event_id와 위치, 반영 상태 applied, 개인 추천 응답과 화면 카드의 request_id를 대조한다. 인기 칸은 제외한다.
- 시간 초과, 미표시, 이전 목록, 대체 추천, 위치 불일치 등은 실패로 남긴다. 실패는 모든 유한 시간 뒤에 놓고 전체 방문 수의 95%를 올림한 순위로 판정한다.
- p95가 실패 구간에 있으면 p95_ms는 null이며 목표 미달이다. failures는 실패 방문 수, over_target은 2500ms를 넘겨 표시된 방문까지 포함한다. complete가 false면 최종 결과로 사용하지 않는다.

### 전용 시험에서 예열 후 요청 받기

공용 토픽에 가짜 행동을 넣지 않도록 전용 Kafka(6파티션)와 Redis DB 1을 같은 시험 파드에만 둔다. 외부 브로커를 광고하는 Kafka 또는 공용 Redis를 연결하지 않는다. 기본 WSGI와 공용 배포는 그대로 유지한다.

- 전용 클라이언트에서 redis와 confluent-kafka를 설치한 뒤 web 디렉터리에서 `python monitoring/warm_home.py --isolated-sidecars DRIVER_HOST`를 실행한다. Spark UI는 4040 포트로 접근 가능해야 한다.
- 웹은 `gunicorn monitoring.ready_wsgi:application`으로 실행하고 클라이언트와 /ready 디렉터리를 공유한다. 웹은 읽기 전용으로 마운트한다. 준비 상태 검사는 같은 파일의 갱신 시각이 2초 이내인지 확인한다.
- 6개 파티션을 순회하며 최소 18개 행동을 보내고, 마지막 4개가 각각 1.5초 미만에 Redis로 반영된 뒤에만 요청을 허용한다. 기동 중에는 503과 Retry-After를 반환한다. 기동과 재예열 시간은 방문 지연과 별도 기록한다.
- 전용 드라이버 파드는 restartPolicy Always와 영속 체크포인트를 사용한다. 자동 복구 시험은 같은 파드에서 프로세스가 종료된 경우에 한한다. 포트 확인만으로 판정 정체나 노드 장애를 감지할 수 없다.
- 동일 노출·클릭 ID의 발행이 진행 중이면 먼저 시작된 발행의 영수증을 최대 250ms 기다린다. 대기 중에는 재전송하지 않는다. 확인하지 못하면 503과 Retry-After를 유지한다.
