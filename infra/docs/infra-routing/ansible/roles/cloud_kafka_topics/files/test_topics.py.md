# test_topics.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_kafka_topics/files/test_topics.py](../../../../../../srcs/ansible/roles/cloud_kafka_topics/files/test_topics.py) |
| 시그니처 | `class TopicTests(unittest.TestCase)`, `def TopicTests.test_scope(self)`, `def TopicTests.test_wrong_cluster(self)`, `def TopicTests.test_missing_read_only(self)`, `def TopicTests.test_drift_blocks_all_creates(self)`, `def TopicTests.test_partial_isr(self)` |
| 파라미터 | self |
| 호출 | desired, check_cluster, reconcile, partition_ok |
| 기능 | 대상 범위, 클러스터 불일치, 읽기 전용 모드, 설정 차이와 복제 누락을 오프라인에서 검증한다. |
