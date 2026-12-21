# kubernetes/ci-cd/frontend/run-tests.sh

| 항목 | 내용 |
|---|---|
| 경로 | [run-tests.sh](../../../../../srcs/kubernetes/ci-cd/frontend/run-tests.sh) |
| 시그니처 | `run-tests.sh` |
| 파라미터 | `$py` |
| 호출 | `set` · `cd` · `python` · `<dynamic>` |
| 기능 | DB 연결 없이 장바구니 워커의 재시도·작업 마무리·재개, HTTP 503, 구매 정책, 추천과 화면 상태를 검사한다. 임시 PostgreSQL에서 계정, 상품 표시·캐시, 가격, 구매 중복 방지와 장바구니 복구 잠금을 검증한다. |
