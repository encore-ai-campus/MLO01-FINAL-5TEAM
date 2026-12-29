# activate.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/postgresql_backup/tasks/activate.yml](../../../../../../srcs/ansible/roles/postgresql_backup/tasks/activate.yml) |
| 시그니처 | `ansible.builtin.uri/Identify current primary`, `ansible.builtin.assert/Require one primary before enabling timers`, `block/Initialize archive and baseline on the primary`, `ansible.builtin.command/Create or validate the stanza`, `ansible.builtin.command/Check WAL archiving`, `ansible.builtin.command/Read backup history`, `ansible.builtin.command/Take the first full backup`, `ansible.builtin.copy/Install backup service and timer`, `ansible.builtin.systemd_service/Enable the midnight timer after baseline creation` |
| 파라미터 | `backup_cmd`, `backup_primary`, `backup_history`, `cloud_pg_validated`, `url`, `status_code`, `that`, `when`, `argv`, `stanza`, `src`, `dest`, `mode`, `loop`, `daemon_reload`, `name`, `enabled`, `state` |
| 호출 | `pgbackrest`, `flock`, `ansible.builtin.uri`, `ansible.builtin.assert`, `block`, `ansible.builtin.command`, `ansible.builtin.copy`, `{{ item }}`, `ansible.builtin.systemd_service` |
| 기능 | Primary에서 저장소와 WAL을 검사하고 클라우드 최초 전체 백업을 자동 복귀와 상호 배제한다. 타이머를 등록한다. |
