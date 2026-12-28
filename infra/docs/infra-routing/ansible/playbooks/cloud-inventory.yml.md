# cloud-inventory.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-inventory.yml](../../../../srcs/ansible/playbooks/cloud-inventory.yml) |
| 시그니처 | `play/Validate the complete Terraform cloud inventory before contacting EC2`, `ansible.builtin.assert/Require the dedicated cloud inventory and its service groups` |
| 파라미터 | `all`, `that`, `fail_msg`, `tags` |
| 호출 | `play`, `ansible.builtin.assert` |
| 기능 | #430의 전체 cloud 그룹과 단일 Redis 배치를 검사한다. |
