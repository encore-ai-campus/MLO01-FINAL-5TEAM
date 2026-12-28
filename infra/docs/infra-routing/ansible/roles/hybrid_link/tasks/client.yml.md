# client.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/tasks/client.yml](../../../../../../srcs/ansible/roles/hybrid_link/tasks/client.yml) |
| 시그니처 | `ansible.builtin.copy/Pin both SSH servers to their verified management keys`, `ansible.builtin.template/Configure the VM as the only SSH initiator`, `ansible.builtin.template/Install a manually started tunnel unit`, `ansible.builtin.systemd_service/Register the unit without opening a connection or enabling boot startup` |
| 파라미터 | `dest`, `owner`, `group`, `mode`, `content`, `src`, `validate`, `name`, `daemon_reload`, `enabled` |
| 호출 | `client.conf.j2`, `hybrid-training-tunnel.service.j2`, `ansible.builtin.copy`, `ansible.builtin.template`, `ansible.builtin.systemd_service` |
| 기능 | VM에서 두 호스트 키를 고정하고 수동으로 여닫는 터널 서비스를 등록한다. |
