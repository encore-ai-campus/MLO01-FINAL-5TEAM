# kubernetes/ci-cd/frontend/run-tests.sh

| 항목 | 내용 |
|---|---|
| 경로 | [run-tests.sh](../../../../../srcs/kubernetes/ci-cd/frontend/run-tests.sh) |
| 시그니처 | `run-tests.sh` |
| 파라미터 | `$py` |
| 호출 | `set` · `cd` · `python` · `<dynamic>` |
| 기능 | DB 연결 없이 장바구니 워커의 재시도 대기와 작업 마무리·재개, DB 오류 시 HTTP 503 응답을 검사한다. 이후 임시 PostgreSQL에서 상품 조회와 장바구니 가격을 검증한다. |
