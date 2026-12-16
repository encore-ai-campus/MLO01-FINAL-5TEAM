# Delta 저장 경로

| 항목 | 내용 |
|---|---|
| 경로 | [storage.yaml](../../../../srcs/kubernetes/delta/storage.yaml) |
| 시그니처 | ConfigMap `delta-storage` |
| 파라미터 | `DATA06_BRONZE_DELTA_URI`, `DATA06_SILVER_DELTA_URI`, `DATA06_GOLD_DELTA_URI`, `DATA06_CHECKPOINT_ROOT`, `core-site.xml` |
| 호출 | 드라이버는 네 URI를 읽고, 드라이버와 실행기의 Hadoop S3A 클라이언트는 `core-site.xml`과 마운트된 JCEKS를 읽는다. |
| 기능 | 팀 RustFS의 테이블과 체크포인트 위치, 엔드포인트, 리전, 자격 증명 공급자를 지정한다. |
