# kubernetes/ci-cd/frontend/run-tests.sh

| 항목 | 내용 |
|---|---|
| 경로 | [run-tests.sh](../../../../../srcs/kubernetes/ci-cd/frontend/run-tests.sh) |
| 시그니처 | `run-tests.sh` |
| 파라미터 | `CI_REDIS_POD_UID` · `$redis` · DJANGO_REPAIR_REDIS_URL · CART_RESTORE_TEST_REDIS_URL · REPLAY_CLOCK_TEST_REDIS_URL · `$py` |
| 호출 | `echo` · `exit` · `set` · `cd` · `python` · `<dynamic>` |
| 기능 | 임시 Redis DB 1·2·3에서 구매 재시도, 장바구니 복원과 재생 시계의 Lua 처리를 검증한다. DB 연결 없이 장바구니 워커의 재시도·작업 마무리·재개, HTTP 503, 구매 정책, 추천과 화면 상태를 검사한다. 임시 PostgreSQL에서 계정, 상품 표시·캐시, 가격, 구매 중복 방지와 장바구니 복구 잠금을 검증한다. 화면 반영·토스 테스트 결제·쿠폰 지갑 테스트는 임시 PostgreSQL에 연결할 수 있는지 확인한 후 두 번째 테스트 묶음에서 한 번만 실행한다. 임시 DB 시작 전에 결제 문구, 쇼핑몰 개편, Kafka 조회 발행기 복구를 모의 환경에서 검사한다. 조회·행동 로그·상품 사진·검색·영수증과 카테고리 검사를 나누고, 카테고리 이력은 임시 PostgreSQL에서 확인한다. |
