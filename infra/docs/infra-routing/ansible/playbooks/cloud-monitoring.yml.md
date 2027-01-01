# cloud-monitoring.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-monitoring.yml](../../../../srcs/ansible/playbooks/cloud-monitoring.yml) |
| 시그니처 | `ansible.builtin.import_playbook/`, `play/Check the native cloud deployment before changing any EC2 host`, `ansible.builtin.import_role/`, `play/Collect host metrics once per private EC2 including the shared Redis host`, `play/Install and verify the native cloud monitoring stack` |
| 파라미터 | `cloud_prometheus_storage_file`, `cloud_kube`, `controlplane`, `name`, `tasks_from`, `tags`, `become`, `cloud`, `aws_node_exporter_enabled` |
| 호출 | `cloud_monitoring`, `render.yml`, `kubernetes`, `verify.yml`, `preflight.yml`, `aws_node_exporter`, `deploy.yml`, `ansible.builtin.import_playbook`, `cloud-inventory.yml`, `play`, `ansible.builtin.import_role` |
| 기능 | 네이티브 클라우드 전용으로 입력과 클러스터를 검사한 뒤 서버 11대의 지표 수집기, Prometheus와 Grafana를 설치하고 검증한다. |
