# Delta 작업 이미지

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile](../../../../srcs/kubernetes/delta/Dockerfile) |
| 시그니처 | Spark 4.2.0 Kubernetes용 data06 이미지 빌드 |
| 파라미터 | `DATA06_IMAGE`, 빌드 컨텍스트의 `table-paths.patch` |
| 호출 | `spark-submit`으로 커넥터를 준비하고 공식 `/opt/entrypoint.sh`로 드라이버·실행기를 기동한다. |
| 기능 | dev의 data06 앱, 저장 경로 변경, Delta·Kafka·Hadoop S3A 의존성을 같은 이미지에 담는다. |
