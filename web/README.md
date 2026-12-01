# Django 손님 상점 · FR-SVC-01

## 개발 환경 실행

1. 이 디렉터리에서 `.env.example`을 `.env`로 복사.
2. `DJANGO_SECRET_KEY`와 `POSTGRES_PASSWORD`에 서로 다른 임의의 비밀값 설정. 각 값 생성 예시 — `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
3. `docker compose up -d --build` 실행. PostgreSQL 마이그레이션 후 웹 서버 기동. 개발 PC 접속 주소 — <http://127.0.0.1:8005/store/>.
4. VM에서 외부 접속이 필요하면 `WEB_BIND_ADDRESS`에 공개할 인터페이스 주소, `DJANGO_ALLOWED_HOSTS`에 접속용 호스트명 또는 IP 설정. 개발용 Django 서버 구성.

## 사용자 흐름

- 상품 목록·상세·장바구니에서 브랜드·카테고리·가격 표시. 초기 상품 4개는 로컬 샘플.
- Django 서명 쿠키 `deskroom_session`으로 손님 식별. PostgreSQL에 수량과 행동 ID 저장.
- 같은 손님·같은 행동 ID 재전송 시 1회 반영. 수량 변경·삭제·전체 비우기 지원.
- 워커에서 커밋된 행동을 Redis에 비동기 반영. 내부 추천 API 골격은 아래 연결 시험에서 사용.

| 요청 | 용도 |
| --- | --- |
| GET `/store/`, `/store/products/<상품 ID>/`, `/store/cart/` | 목록·상세·장바구니 |
| GET `/api/cart/` | 현재 손님 장바구니 |
| POST `/api/cart/add/`, `/api/cart/remove/` | 상품 ID와 행동 ID로 담기·삭제 |
| POST `/api/cart/update/` | 상품 ID·수량·행동 ID로 수량 지정 |
| POST `/api/cart/clear/` | 행동 ID로 전체 비우기 |

변경 요청은 같은 브라우저 세션의 CSRF 토큰을 `X-CSRFToken` 헤더에 전달. 요청 본문은 JSON, 필드명은 `product_id`, `quantity`, `event_id`(UUID).

- 같은 상품은 최대 99개. 99개에서 새로 담기를 요청하면 409. 마지막으로 성공한 행동 ID를 같은 내용으로 재전송하면 200이고 수량·순번은 그대로 유지.
- 장바구니 DB 조회 장애 시 목록·상세는 마지막으로 읽은 공개 상품 정보 사용. 조회 이력이 없으면 초기 샘플 4개 표시. 장바구니 화면과 API는 빈 수량과 장애 표시(`unavailable: true`)로 응답. 변경 요청은 503. 복구 후 기존 장바구니 다시 조회 가능.

## 장바구니 DB 이관

`store.0004_team_cart_schema`는 `web.cart`, `web.cart_line`, `web.cart_action`을 생성한다. 줄과 행동의 `product_id`는 상품 테이블에 종속되지 않는 `bigint`다. 기존 샘플 URL은 유지하고 문자 상품에는 로컬 전용 음수 번호를 부여한다. 공용 상품에는 실제 숫자 상품 ID를 사용한다. [팀 DB 설계 4.4](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/ec2c2a89e217cdac7527582dc6013f38db93903b/docs/DB_%EC%84%A4%EA%B3%84.md#L333)

기존 설치는 DB 백업 후 장바구니를 쓰는 웹과 반영 워커를 중지한 상태에서 이관한다. 마이그레이션 계정에는 스키마 생성과 기존 테이블 변경 권한이 필요하다. 기존 카트 데이터가 있으면 원래 세 테이블을 `web_cart_legacy_0003`에 보관한다. 숫자 상품과 유효한 수량·행동만 있는 카트는 순번·행동 ID와 함께 새 테이블로 복사한다. 문자 상품이 섞였거나 수량이 99를 넘는 카트는 원본 전체를 보관한다. 같은 이름의 대상 테이블이 이미 있으면 이관 전체가 롤백된다. 이관 후 되돌릴 때는 백업 복원이 필요하다.

## 추천 서버 연결 시험

- 개발 PC에서 첫 실행 시 `web/`에서 `python -c "from pathlib import Path; import secrets; Path('.env.recommendation-token').open('x').write(secrets.token_urlsafe(48))"` 실행. 그 뒤 `docker compose -f compose.yaml -f compose.recommendations.yaml up -d --build`로 기동.
- PC 2 추천 서버는 `web/recommendation_api/`를 빌드 컨텍스트로 사용. 실행 명령은 `uvicorn main:app --host 0.0.0.0 --port 8000 --no-access-log`. PC 3 웹 VM에서 접근 가능한 내부 포트를 인프라 담당과 지정.
- PC 3 Django에 `RECOMMENDATION_API_HOST=192.168.0.231:<합의한 내부 포트>` 설정. 두 앱에 같은 임의 토큰을 `/run/secrets/recommendation_token` 파일로 읽기 전용 제공. 팀 VM의 기존 DB·Redis 설정과 Ansible 배포 구성을 사용. 이 연결에 추가 DB 마이그레이션 없음.
- 배포 후 PC 3 웹 주소에서 `GET /api/recommendations/` 요청. Django가 내부 토큰으로 PC 2의 `POST /internal/recommendations`를 호출. 기대 응답은 HTTP 200, `status=stub`, 빈 추천 목록. 응답의 `request_id`가 두 서버 로그에 모두 있는지 확인.
