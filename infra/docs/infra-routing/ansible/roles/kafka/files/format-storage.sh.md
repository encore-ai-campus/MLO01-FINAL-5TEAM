# Kafka 저장소 초기화

| 항목 | 내용 |
|---|---|
| 경로 | [format-storage.sh](../../../../../../srcs/ansible/roles/kafka/files/format-storage.sh) |
| 시그니처 | `format-storage.sh DATA_DIR CLUSTER_ID NODE_ID KAFKA_HOME CONFIG [--check]` |
| 파라미터 | `$1` 로그 디렉터리, `$2` 클러스터 ID, `$3` 노드 ID, `$4` 설치 경로, `$5` 설정 경로, 선택 인자 `--check`로 사전 검사만 수행 |
| 호출 | `flock`, `grep`, `find`, `kafka-storage.sh format` |
| 기능 | 디렉터리를 잠근 뒤 빈 저장소를 초기화한다. 기존 저장소는 ID를 확인하고, 불일치하거나 비어 있지 않은 미식별 경로에서는 실패한다. |
