# identity.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/tasks/identity.yml](../../../../../../srcs/ansible/roles/hybrid_link/tasks/identity.yml) |
| 시그니처 | `ansible.builtin.command/Leave a running job alone during reconfiguration`, `ansible.builtin.stat/Protect an existing monitoring setup if the site file was omitted`, `ansible.builtin.user/Create the local SSH client account`, `ansible.builtin.file/Keep the VM key directory private`, `ansible.builtin.command/Generate a dedicated private key on the VM only`, `ansible.builtin.file/Give only the client account access to the private key`, `ansible.builtin.command/Read only the public half of the VM identity` |
| 파라미터 | `hybrid_monitoring`, `path`, `name`, `system`, `shell`, `home`, `create_home`, `state`, `owner`, `mode`, `argv`, `creates` |
| 호출 | `systemctl`, `ssh-keygen`, `ansible.builtin.command`, `ansible.builtin.stat`, `ansible.builtin.user`, `ansible.builtin.file` |
| 기능 | 활성 터널과 기존 모니터링 설정을 보호하고 전용 VM 계정과 키를 생성해 공개키만 읽는다. |
