# server.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/tasks/server.yml](../../../../../../srcs/ansible/roles/hybrid_link/tasks/server.yml) |
| 시그니처 | `ansible.builtin.slurp/Read the server public key through the authenticated management connection`, `ansible.builtin.apt/Install the PostgreSQL probe only on the training EC2`, `ansible.builtin.user/Create an unprivileged account without a login shell`, `ansible.builtin.blockinfile/Restrict the dedicated account without changing admin SSH access`, `ansible.builtin.command/Check effective forwarding restrictions before authorizing the VM`, `ansible.builtin.assert/Require the isolated tunnel policy`, `ansible.builtin.systemd_service/Reload validated SSH policy without restarting the admin connection`, `ansible.builtin.copy/Authorize only the VM public key for forwarding` |
| 파라미터 | `hybrid_dispatch`, `hybrid_vm_key`, `src`, `name`, `state`, `cache_valid_time`, `when`, `system`, `create_home`, `shell`, `path`, `marker`, `block`, `validate`, `argv`, `that`, `dest`, `content`, `owner`, `group`, `mode` |
| 호출 | `forwarding.conf.j2`, `sshd`, `ansible.builtin.slurp`, `ansible.builtin.apt`, `ansible.builtin.user`, `ansible.builtin.blockinfile`, `ansible.builtin.command`, `ansible.builtin.assert`, `ansible.builtin.systemd_service`, `ansible.builtin.copy` |
| 기능 | 배스천과 학습 서버에서 터널 전용 계정의 전달 대상을 제한하고 실행 기능이 켜진 경우에만 EC2의 SSH 포트를 허용한다. |
