# RustFS Delta 계정의 추가 권한

| 항목 | 내용 |
|---|---|
| 경로 | [delta-layer-access.json](../../../../srcs/support/rustfs/delta-layer-access.json) |
| 시그니처 | S3 호환 정책 `ListBronzeAndGoldDeltaPrefixes`, `WriteBronzeAndGoldDeltaTables` |
| 파라미터 | `team5-shop-test`의 `bronze/shop_events`, `gold/session_features` |
| 호출 | RustFS에서 기존 `team5-spark-delta` 계정에 추가로 연결한다. |
| 기능 | 지정한 두 경로의 목록 조회, 데이터와 Delta 로그의 읽기·쓰기·삭제, 멀티파트 처리를 허용한다. |
