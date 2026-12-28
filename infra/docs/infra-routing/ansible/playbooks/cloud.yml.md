# cloud.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud.yml](../../../../srcs/ansible/playbooks/cloud.yml) |
| 시그니처 | `ansible.builtin.import_playbook/` |
| 파라미터 | 없음 |
| 호출 | `ansible.builtin.import_playbook`, `cloud-inventory.yml`, `onprem.yml` |
| 기능 | 인벤토리 검사를 통과한 AWS 서버에 기존 기반 설치 순서를 적용한다. |
