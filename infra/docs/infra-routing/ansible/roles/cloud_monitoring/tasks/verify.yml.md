# verify.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_monitoring/tasks/verify.yml](../../../../../../srcs/ansible/roles/cloud_monitoring/tasks/verify.yml) |
| 시그니처 | `ansible.builtin.command/Wait for both cloud monitoring deployments`, `ansible.builtin.command/Confirm both monitoring claims are bound after scheduling the pods`, `ansible.builtin.command/Check the mounted Prometheus configuration`, `ansible.builtin.command/Check Grafana database health through the cluster API`, `ansible.builtin.command/Wait for all cloud nodes to report CPU, memory and root disk samples`, `ansible.builtin.assert/Match each reported host, service and private endpoint with the inventory` |
| 파라미터 | `cloud_kube`, `cloud_targets`, `cloud_samples`, `argv`, `loop`, `api`, `selector`, `identity`, `cloud_health_query`, `samples`, `metrics`, `that` |
| 호출 | `kubectl`, `promtool`, `ansible.builtin.command`, `ansible.builtin.assert` |
| 기능 | 배포와 PVC, Grafana DB, Prometheus 설정을 검사한다. 수집된 11대의 CPU·메모리·루트 디스크 표본과 인벤토리의 라벨과 주소를 대조한다. |
