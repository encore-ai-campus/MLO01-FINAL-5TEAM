# server.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/tasks/server.yml](../../../../../../srcs/ansible/roles/hybrid_link/tasks/server.yml) |
| 시그니처 | `ansible.builtin.slurp/Read the server public key through the authenticated management connection`, `ansible.builtin.apt/Install the PostgreSQL probe only on the training EC2`, `ansible.builtin.user/Create an unprivileged account without a login shell`, `ansible.builtin.blockinfile/Restrict the dedicated account without changing admin SSH access`, `ansible.builtin.command/Check effective forwarding restrictions before authorizing the VM`, `ansible.builtin.assert/Require the isolated tunnel policy`, `ansible.builtin.systemd_service/Reload validated SSH policy without restarting the admin connection`, `ansible.builtin.copy/Authorize only the VM public key for forwarding` |
| 파라미터 | `inventory_hostname`, `hostvars`, `hybrid_dispatch`, `hybrid_monitoring`, `src`, `name`, `state`, `cache_valid_time`, `when`, `system`, `create_home`, `shell`, `path`, `marker`, `block`, `validate`, `argv`, `allowed_ports`, `that`, `dest`, `content`, `owner`, `group`, `mode` |
| 호출 | `forwarding.conf.j2`, `sshd`, `ansible.builtin.slurp`, `ansible.builtin.apt`, `ansible.builtin.user`, `ansible.builtin.blockinfile`, `ansible.builtin.command`, `ansible.builtin.assert`, `ansible.builtin.systemd_service`, `ansible.builtin.copy` |
| 기능 | 배스천의 학습 서버 SSH 경로와 학습 서버의 허용 포트를 제한하고 실제 SSH 정책을 검사한 뒤 VM 공개키를 등록한다. |
