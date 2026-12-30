# kubernetes/ci-cd/argocd/live_probe.py

| 항목 | 내용 |
|---|---|
| 경로 | [live_probe.py](../../../../../srcs/kubernetes/ci-cd/argocd/live_probe.py) |
| 시그니처 | `def journal_records(client, journal, kafka)` · `def owner(admin, topic, journal)` · `def inspect()` |
| 파라미터 | admin, client, journal, kafka, topic |
| 호출 | policy_checks.probe → inspect |
| 기능 | 상태 토픽 복제 수와 최소 ISR을 확인한다. Kafka 상태 저널의 커밋된 cursor와 contract, 현재 소유자 및 입력 범위를 조회한다. |
