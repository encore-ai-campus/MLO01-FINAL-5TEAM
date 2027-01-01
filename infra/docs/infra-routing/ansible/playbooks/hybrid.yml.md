# hybrid.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/hybrid.yml](../../../../srcs/ansible/playbooks/hybrid.yml) |
| 시그니처 | `ansible.builtin.import_playbook/`, `play/Check the approved GitOps ML worker pair on the controller`, `ansible.builtin.set_fact/Read the explicit worker release file`, `ansible.builtin.assert/Pin the training image to the matching Git commit and digest`, `play/Prepare the dedicated training instance without dispatching a job`, `ansible.builtin.setup/Gather distribution facts only for an installation` |
| 파라미터 | `hybrid_worker_release`, `hybrid`, `hybrid_release`, `tags`, `that`, `fail_msg`, `hybrid_train_image`, `become`, `gather_subset`, `filter` |
| 호출 | `hybrid_training`, `ansible.builtin.import_playbook`, `hybrid-inventory.yml`, `play`, `ansible.builtin.set_fact`, `ansible.builtin.assert`, `preflight.yml`, `ansible.builtin.setup` |
| 기능 | 고정한 GitOps 학습 이미지와 EC2 사양을 검사하고 학습 서버를 준비한다. |
