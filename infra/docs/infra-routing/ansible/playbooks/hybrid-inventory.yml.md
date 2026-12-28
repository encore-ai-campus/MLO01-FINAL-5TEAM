# hybrid-inventory.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/hybrid-inventory.yml](../../../../srcs/ansible/playbooks/hybrid-inventory.yml) |
| 시그니처 | `play/Validate the isolated hybrid inventory before connecting`, `ansible.builtin.assert/Require one Terraform training host and its SSH jump` |
| 파라미터 | `expected_hostname`, `expected_vcpus`, `expected_memory_gib`, `ansible_host`, `ansible_ssh_common_args`, `all`, `that`, `fail_msg`, `tags` |
| 호출 | `play`, `ansible.builtin.assert` |
| 기능 | 배스천을 경유하는 단일 학습 EC2 인벤토리만 허용한다. |
