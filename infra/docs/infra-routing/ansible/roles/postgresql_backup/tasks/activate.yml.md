# ansible/roles/postgresql_backup/tasks/activate.yml

| 항목 | 내용 |
|---|---|
| 경로 | [activate.yml](../../../../../../srcs/ansible/roles/postgresql_backup/tasks/activate.yml) |
| 시그니처 | `ansible.builtin.uri/Identify current primary` · `ansible.builtin.assert/Require one primary before enabling timers` · `block/Initialize archive and baseline on the primary` · `ansible.builtin.command/Create or validate the stanza` · `ansible.builtin.command/Check WAL archiving` · `ansible.builtin.command/Read backup history` · `ansible.builtin.command/Take the first full backup` · `ansible.builtin.copy/Install backup service and timer` · `ansible.builtin.systemd_service/Enable the midnight timer after baseline creation` |
| 파라미터 | `url` · `status_code` · `that` · `backup_cmd` · `when` · `argv` · `stanza` · `src` · `dest` · `mode` · `loop` · `daemon_reload` · `name` · `enabled` · `state` |
| 호출 | `ansible.builtin.uri` · `ansible.builtin.assert` · `block` · `ansible.builtin.command` · `ansible.builtin.copy` · `{{ item }}` · `ansible.builtin.systemd_service` |
| 기능 | ansible.builtin.uri/Identify current primary · ansible.builtin.assert/Require one primary before enabling timers · block/Initialize archive and baseline on the primary 등 tasks 구성을 관리한다. |
