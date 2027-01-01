# cloud-app-config.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-app-config.yml](../../../../srcs/ansible/playbooks/cloud-app-config.yml) |
| 시그니처 | `ansible.builtin.import_playbook/`, `play/Prepare native cloud application and monitoring Secrets` |
| 파라미터 | `controlplane`, `become`, `gather_facts`, `any_errors_fatal`, `roles` |
| 호출 | `ansible.builtin.import_playbook`, `cloud-inventory.yml`, `play`, `cloud_secrets` |
| 기능 | 클라우드 인벤토리를 확인한 뒤 컨트롤 플레인에서 앱 및 Grafana용 Secret 9개를 준비한다. |
