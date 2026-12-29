# topics.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_kafka_topics/files/topics.py](../../../../../../srcs/ansible/roles/cloud_kafka_topics/files/topics.py) |
| 시그니처 | `def desired(run_id)`, `def kafka_cli(directory, brokers)`, `def kafka_cli.run(tool, *args)`, `def check_cluster(run, cluster, brokers)`, `def partition_ok(line, ids)`, `def check_topic(name, spec, lines, ids)`, `def inspect(run, topics, ids)`, `def create(run, name, spec)`, `def reconcile(run, topics, ids, action)`, `def main(action, directory, cluster, mapping, run_id)` |
| 파라미터 | run_id, brokers, directory, tool, args, run, cluster, line, ids, name, spec, lines, topics, action, mapping |
| 호출 | check_cluster, desired, reconcile, inspect, create, subprocess.run |
| 기능 | KRaft 클러스터·브로커를 확인하고 지정된 토픽 중 누락분만 생성한 뒤 설정과 동기화 상태를 검증한다. |
