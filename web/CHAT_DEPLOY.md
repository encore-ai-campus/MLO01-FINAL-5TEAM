# 7주 백엔드 02 · 대화형 상품 추천 배포 명세

이 문서는 PR #481 후속 로컬 변경분 기준이다. #481만 받은 이미지에는 통합 라우트가 없다. 별도 서버와 새 공개 포트는 필요 없다. 코드 병합과 이미지 검증을 마친 뒤 활성화한다.

## 요청 경로

홈 /store/home/ → 동일 출처 POST /api/chat/ → Django → Bearer 인증 POST /internal/chat → 기존 FastAPI 워커.
Django에서 CSRF, 서명된 페이지, 로그인 범위, 행동 처리 위치를 확인한다. 브라우저는 질문 또는 초기화만 전송한다. 사용자 ID와 세션은 서버가 결정한다. 실시간 홈의 로그인 및 익명 세션을 지원한다. 과거 카탈로그와 재생 화면에서는 버튼을 숨긴다. 상품 선택은 /store/products/{상품 ID}/ 로 이동한다.

## 이미지와 변경 감지

1. 기존 web 빌드 컨텍스트에서 web/Dockerfile로 Django 이미지를 재빌드한다. cartsite, store, templates, static 외에 preview323/web_auth323.py를 포함한다. Django 추가 패키지는 없다.
2. 같은 커밋의 web/recommendation_api/Dockerfile을 기존 named context 설정 그대로 빌드한다. /app에 chat_conditions.py, chat_turn.py, chat_state.py가 포함된다.
3. 챗봇을 켤 때는 2단계의 API 이미지를 기반으로 아래 추가 레이어를 빌드한다. 빌드 컨텍스트는 저장소 루트다. API_IMAGE는 레지스트리의 고정 digest를 쓴다. 실행 명령은 기존 Uvicorn 명령을 상속한다.

```bash
docker build -f web/recommendation_api/Dockerfile.chat --build-arg API_IMAGE="$API_IMAGE" -t "$CHAT_IMAGE" .
```

- /opt/team/web/preview323 아래 chat_route.py, daily323.py, history323.py, resources323.py, search323.py, session323.py, shopping.py를 배치한다. 이 경로를 기존 PYTHONPATH 앞에 추가한다.
- /opt/team/libs/llm에 evidence_check.py, wording.py, interpretation·explanation·evidence의 schema.json, /opt/team/data-pipeline/data08에 name_vectors.py를 포함한다.
- 추가 패키지는 requirements-chat.txt로 고정한다. httpx 0.29.0, jsonschema 4.26.0, onnxruntime 1.32.0, tokenizers 0.22.2. 로컬에서 tokenizers 1.0.1은 enable_truncation 호출이 실패했다.
- Jenkins 변경 감지에 위 코드와 Dockerfile.chat, 전용 dockerignore, requirements-chat.txt를 포함한다. web_auth323.py는 Django도 재빌드한다. 기존 독립 실행용 server.py와 prepare.py는 실행하지 않는다.

## 환경변수와 권한

| 대상 | 설정 | 값 및 용도 |
|---|---|---|
| 웹·API | CHAT_ENABLED | 기본 0. API에 먼저 1을 적용하고 검증 후 웹을 1로 변경 |
| 웹 | RECOMMENDATION_API_HOST | 기존 내부 서비스 host:port 유지 |
| 웹·API | /run/secrets/recommendation_token | 기존 동일 Secret을 읽기 전용으로 마운트. 내부 URL 외부 공개 금지 |
| API | CHAT_ASSETS | /mnt/chat, 읽기 전용. 약 140 MiB의 시연 파일 |
| API | CHAT_DAILY_ROOT | /mnt/dates. 날짜별 자료를 읽기 전용으로 마운트한다. CHAT_DAY는 독립 시험용이다. |
| API | CHAT_LOG_DIR | /var/log/shop-chat, nobody 쓰기 가능. 워커별 부하 및 보관 주기 확인. turns.jsonl에 마스킹된 질문이 남으므로 접근 제한 |
| API | REC_CURRENT_KEY, REC_BUNDLE_BUCKET | 기존 추천 번들 설정 유지. 요청마다 선택된 LightGBM과 정책, 관계표 버전을 함께 사용. CHAT_RANK_PATH 불필요 |
| API | REC_RELATION_DSN | 기존 풀 사용. catalog.product_history, rec.item_neighbor, rec.recommendation_relation_version SELECT와 스키마 USAGE 확인. 읽기 전용 트랜잭션 |
| API | REC_FEATURE_SENTINELS, REC_FEATURE_MASTER_NAME | 기존 Sentinel 접속 및 Redis Secret 유지. 실시간 DB 1과 재생 시계 조회 전용 DB 0 사용 |
| API | CHAT_ENDPOINT, CHAT_MODEL, CHAT_API_KEY | HTTPS 채팅 완성 URL, 모델명, 필요 시 Secret 주입. 운영은 사전·이름 벡터 해석 후 explanation.v1만 호출한다. 미연결·응답 실패 시 상품 순서를 유지하고 고정 문구를 표시한다. |

Redis는 rec:redis:recovered와 기존 rec:feat:* 조회, INFO server 및 rec:chat:v1:*에 한정한 GET·SET EX와 WATCH/MULTI/EXEC 등 트랜잭션 권한을 확인한다. 대화 TTL은 1,800초다. 모든 워커가 같은 DB 1을 쓴다. DB 0은 rec:clock:current의 status, replay_run_id, replay_time_utc만 HMGET으로 읽는다. 재생 체크포인트는 사용하지 않는다.

## 읽기 전용 자료

CHAT_ASSETS 루트에 다음 상대 경로를 유지한다. assets.sha256으로 대조한다.

- 재생 시에는 /mnt/dates에 manifest.json, catalog.json.gz, YYYY-MM-DD.json.gz를 둔다. demo08.json과 demo09.json은 로컬 회귀 시험용이다.
- week7-data03/v3-multilingual-e5-small/names.csv, vectors.npy — 384차원 이름 벡터와 순서가 일치하는 이름 목록
- week7-data03/models/multilingual-e5-small/model_int8.onnx, tokenizer.json, revision — 로컬 CPU 인코더
- 날짜별 자료는 preview323/README.md에 따라 build_days.py와 export_days.py로 생성한다. 실행 중에는 원본 Parquet가 필요 없다.

## 검수와 복귀

1. 새 API 이미지를 격리 배포한 뒤 챗봇 활성화 상태에서 기동, 내부 인증 누락 401, Redis 복구 표시 누락 503, DB 권한, 모델 번들 및 리소스 사용량을 확인한다. 워커마다 ONNX와 카탈로그가 로드된다.
2. Django를 연결하고 로그인 후 스마트폰 → 그중에 싼 순 → 새 대화를 실행한다. 첫 10개 결과, 가격 정렬, 구매 상품 제외, 워커 전환 후 조건 유지, 상세 링크, 초기화를 확인한다. 잘못된 화면·로그인 범위는 403, 처리 위치 미도달·충돌은 409로 처리한다. POST를 자동 재전송하지 않는다.
3. 문제 시 웹 CHAT_ENABLED를 먼저 0으로 바꾸고 API도 0 또는 이전 이미지로 복귀한다. Redis 전체 삭제는 불필요하다.

## 12/29 로컬 검증 범위

단위 시험 12개 통과. 두 날짜 모두 실제 Chrome → Django → HTTP → FastAPI 질문·후속 정렬·초기화 200, JavaScript 오류 0건. 모델은 보관된 18피처 LightGBM, 실제 E5 인코더 및 벡터를 사용했다. 로그인은 로컬 SQLite 시험 세션, Redis는 fakeredis 및 시험 서버 식별자, PostgreSQL 조회는 비동기 시험 응답, 일반 홈·장바구니 데이터는 시험용이다. 대화 저장 객체 교체는 별도 프로세스 장애 시험과 구분한다. 운영 이미지 빌드, 실제 PostgreSQL·Redis 권한, 실제 LLM과 공용 배포는 미검증이다.
