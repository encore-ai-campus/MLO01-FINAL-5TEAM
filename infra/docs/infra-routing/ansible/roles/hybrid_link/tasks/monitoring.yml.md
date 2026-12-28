# monitoring.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/tasks/monitoring.yml](../../../../../../srcs/ansible/roles/hybrid_link/tasks/monitoring.yml) |
| 시그니처 | `ansible.builtin.command/Check that an existing relay belongs to this playbook`, `block/Configure monitoring on the selected worker without starting the SSH tunnel`, `ansible.builtin.wait_for/Refuse a conflicting worker port before installing the relay`, `ansible.builtin.copy/Install the restricted discovery and scrape endpoints`, `ansible.builtin.template/Bind the relay to the private address from the worker inventory`, `ansible.builtin.systemd_service/Keep discovery available while the training host is powered off`, `ansible.builtin.command/Confirm the private discovery listener`, `block/Remove only a previously managed relay on explicit opt-out`, `ansible.builtin.systemd_service/Disable discovery`, `ansible.builtin.file/Remove the relay and its unit`, `ansible.builtin.systemd_service/Forget the removed unit` |
| 파라미터 | `hybrid_monitoring`, `hybrid_prometheus_sources`, `hybrid_metrics_unit`, `ansible_host`, `argv`, `when`, `host`, `port`, `state`, `timeout`, `loop`, `src`, `dest`, `owner`, `group`, `mode`, `name`, `daemon_reload`, `enabled`, `path` |
| 호출 | `ss`, `ansible.builtin.command`, `block`, `ansible.builtin.wait_for`, `ansible.builtin.copy`, `metrics.py`, `ansible.builtin.template`, `hybrid-training-metrics.service.j2`, `ansible.builtin.systemd_service`, `ansible.builtin.file` |
| 기능 | 워커 포트와 관리 표시를 확인하고 터널 제어와 별도로 사설 지표 중계 서비스를 설치하거나 제거한다. |
