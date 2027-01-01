# main.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_postgresql_restore/tasks/main.yml](../../../../../../srcs/ansible/roles/cloud_postgresql_restore/tasks/main.yml) |
| 시그니처 | `ansible.builtin.uri/Recheck local Patroni role immediately before the drill`, `ansible.builtin.assert/Refuse primary, unhealthy, paused or changed nodes`, `ansible.builtin.command/Restore into a private scratch directory under a separate transient account`, `ansible.builtin.uri/Confirm the live replica is still streaming after the isolated process stopped`, `ansible.builtin.debug/Report the verified backup, recovery target and replay position` |
| 파라미터 | `cloud_restore_host`, `cloud_restore_time`, `pg_cloud_patroni`, `url`, `use_proxy`, `that`, `argv`, `stdin`, `expand_argument_vars`, `msg` |
| 호출 | `systemd-run`, `drill.py`, `ansible.builtin.uri`, `ansible.builtin.assert`, `ansible.builtin.command`, `ansible.builtin.debug` |
| 기능 | 복제본을 재확인하고 운영 DB와 경로가 분리된 임시 계정에서 복원한 뒤 운영 복제 상태를 다시 점검한다. |
