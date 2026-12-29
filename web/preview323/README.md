# 대화형 상품 추천 · 7주 백엔드 02

이 디렉터리는 격리 실행용이다. 공용 웹 URL과 이미지 빌드는 바꾸지 않는다. 두 실행 방식을 구분한다.

- 단독 미리보기는 server.py가 127.0.0.1에서 화면과 검색을 제공한다. 예시 세션은 이 프로세스 안에만 있다.
- Django 연동은 web_auth323.chat_view와 session323.SessionStore를 사용한다. 아래와 같이 인증한 웹 요청을 내부 추천 워커에 전달한다. 여러 프로세스가 전용 Redis DB 1을 공유한다.

## 실행 자료

저장소 루트에서 PYTHONPATH에 루트, web/recommendation_api, web/preview323, data-pipeline을 넣는다. VM 연동 시 운영 API의 online_features 경로도 필요하다. 로컬 검증은 Python 3.12, NumPy, LightGBM, HTTPX, jsonschema, data08/name_vectors.py의 인코더 환경, Chrome과 Node Playwright를 사용한다. 원본 데이터나 비밀값은 커밋하지 않는다.

- CHAT_ASSETS 아래 demo08.json과 demo09.json은 시점이 고정된 카탈로그다. 재생성하려면 같은 디렉터리에 catalog.js, product-history.csv, week7-data03/verified-08 및 verified-09의 stats.parquet를 놓고 DuckDB 환경에서 prepare.py를 실행한다.
- 이름 벡터는 week7-data03/v3-multilingual-e5-small/{names.csv,vectors.npy}, 인코더는 week7-data03/models/multilingual-e5-small, 이미지는 loupang-studio/products/{상품 ID}.png를 사용한다.
- CHAT_RANK_PATH는 기존 모델의 ranker.txt 절대 경로다. CHAT_LOG_DIR은 저장소 밖의 쓰기 가능한 전용 기록 디렉터리다.
- CHAT_DAY는 08 또는 09다. 2019년 11월의 두 시점은 시험용이며 시연 날짜가 정해지면 해당 스냅샷으로 교체한다.
- CHAT_ENDPOINT를 비워 두면 사전과 이름 벡터만 사용한다. 실제 연결 시 HTTPS 채팅 완성 URL, CHAT_MODEL과 필요한 경우 CHAT_API_KEY를 서버에만 주입한다. interpretation.v1과 explanation.v1을 반환하는 OpenAI 호환 엔드포인트를 가정한다.

## 검증

web/recommendation_api에서 python -m unittest test_chat_conditions test_chat_turn test_chat_state를 실행한다. web/preview323에서 python verify_local.py를 날짜별로 실행한다. 09에는 모의 응답 장애와 실제 Chrome 시험도 포함한다. python server.py로 시작하면 기본 포트는 18324다.

## 인증 연동 경계

Django에서 POST /api/chat/에 chat_view(transport)를 등록한다. 화면의 signed context, login scope, CSRF와 처리 위치를 검증한 뒤 transport가 신뢰된 내부 채널로만 요청을 전달한다. 로그인 ID·브라우저 키를 질문 본문에서 받지 않는다. 브라우저에 내부 API를 공개하지 않는다. 기존 화면의 cart_common.js, screen_flow.js, data-context 속성을 사용한다.

추천 워커는 await SessionStore().respond(payload, client, pg, policy, version)을 호출한다. client는 DB 1 고정 비동기 Redis, pg는 읽기 전용 PostgreSQL 연결, policy와 version은 같은 모델의 정책과 관계표 버전이다. 반환값은 HTTP 상태 코드와 JSON 본문이다. 처리 위치 미도달 또는 다른 요청과 충돌하면 409를 반환한다. 워커는 충돌한 질문을 자동 재실행하지 않는다.

대화의 무활동 만료는 30분이다. 새 대화는 빈 상태로 덮어쓰고, 로그인 범위 및 행동 세션이 달라지면 이전 내용을 복원하지 않는다. 계정 이력은 매번 다시 읽는다. 마스킹된 대화 감사 로그와 Redis의 대화 상태는 별도다. 복수 워커 시험은 직렬 워커 두 개와 공유 Redis 하나를 사용했다. 운영 배포 전에는 내부 경로와 데이터 마운트, 모델 응답 규격, 실제 지연을 확인한다.
