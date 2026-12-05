# On-Premises Inventory

| 항목 | 내용 |
|---|---|
| 경로 | [hosts.yml](../../../../../srcs/ansible/inventories/onprem/hosts.yml) |
| 시그니처 | Ansible YAML 인벤토리. `onprem`에 `controlplane`, `workers`, `redis_servers`, `postgresql`, `etcd`, `haproxy`, `kafka` 그룹이 있다. `etcd`와 `haproxy`는 각각 `postgresql`을 자식 그룹으로 두고 같은 DB VM 3대에서 실행된다. |
| 파라미터 | 호스트별 `ansible_host`, `ansible_user`, `expected_vcpus`, `expected_memory_gib`. 그룹의 `expected_hostname`은 게스트 이름이며, Kubernetes의 `k8s_node_name`은 인벤토리 호스트 이름을 사용한다. Kafka 그룹은 `kafka_cluster_id`를 공유하며 호스트별 `kafka_node_id`는 1, 2, 3이다. |
| 호출 | `infra/srcs/ansible/`에서 `ansible-inventory -i inventories/onprem/hosts.yml --graph onprem`으로 그룹과 호스트를 조회한다. |
| 기능 | 내부망 VM 12대를 전체 또는 서비스 그룹별로 선택한다. |
