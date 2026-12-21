# kubernetes/ci-cd/backend/model-http.sql

| 항목 | 내용 |
|---|---|
| 경로 | [model-http.sql](../../../../../srcs/kubernetes/ci-cd/backend/model-http.sql) |
| 시그니처 | `CREATE SCHEMA` · `CREATE TABLE` · `INSERT` |
| 파라미터 | `id` |
| 호출 | `rec` · `rec.recommendation_relation_version` · `rec.item_neighbor` · `catalog` · `catalog.product_history` |
| 기능 | SQL에서 `rec` · `rec.recommendation_relation_version` · `rec.item_neighbor` 테이블을 사용한다. |
