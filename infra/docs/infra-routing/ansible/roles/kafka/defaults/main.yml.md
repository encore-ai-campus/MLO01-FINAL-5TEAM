# Kafka 배포판

| 항목 | 내용 |
|---|---|
| 경로 | [main.yml](../../../../../../srcs/ansible/roles/kafka/defaults/main.yml) |
| 시그니처 | 역할 `kafka`의 기본 변수 |
| 파라미터 | `kafka_home`, `kafka_archive_url`, `kafka_archive_sha512`, `kafka_data_dir` |
| 호출 | `roles/kafka/tasks/main.yml`에서 참조 |
| 기능 | Apache Kafka 배포판의 위치와 검증할 체크섬, 데이터 경로를 정한다. |
