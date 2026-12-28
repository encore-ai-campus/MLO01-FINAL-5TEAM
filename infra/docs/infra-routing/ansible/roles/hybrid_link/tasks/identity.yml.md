# identity.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/tasks/identity.yml](../../../../../../srcs/ansible/roles/hybrid_link/tasks/identity.yml) |
| 시그니처 | `ansible.builtin.command/Leave a running job alone during reconfiguration`, `ansible.builtin.user/Create the local SSH client account`, `ansible.builtin.file/Keep the VM key directory private`, `ansible.builtin.command/Generate a dedicated private key on the VM only`, `ansible.builtin.file/Give only the client account access to the private key`, `ansible.builtin.command/Read only the public half of the VM identity` |
| 파라미터 | `name`, `system`, `shell`, `home`, `create_home`, `path`, `state`, `owner`, `mode`, `argv`, `creates` |
| 호출 | `ssh-keygen`, `ansible.builtin.command`, `ansible.builtin.user`, `ansible.builtin.file` |
| 기능 | 터널이 중지된 상태에서 VM의 전용 사용자와 SSH 키를 준비한다. |
