# kubernetes/ci-cd/backend/run-tests.sh

| 항목 | 내용 |
|---|---|
| 경로 | [run-tests.sh](../../../../../srcs/kubernetes/ci-cd/backend/run-tests.sh) |
| 시그니처 | `run-tests.sh` |
| 파라미터 | `CI_REDIS_POD_UID` · `$redis` · DETAIL_TEST_DSN · DETAIL_TEST_REDIS_URL · `$suite` |
| 호출 | `echo` · `exit` · `set` · `sh` |
| 기능 | 날짜별 추천 통계의 UTC 경계·손상 처리와 Redis 시계 조회를 합성 자료로 검사한다.  상품 상세 추천의 구매 이력과 복구 표시, 가격 시점과 순위를 임시 PostgreSQL 및 Redis DB 0으로 검증한다. 로컬 데이터와 루프백 HTTP로 인증, 추천 입력·순위, 모델 갱신, 과부하, 장애 대응, 지표와 부하 결과 집계를 검증한다. 임시 PostgreSQL에서는 전환 예측, 피드백, 쿠폰 재시도와 중복 발급 방지를 검사한다. |
