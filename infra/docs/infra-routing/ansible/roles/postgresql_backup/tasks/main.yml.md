# ansible/roles/postgresql_backup/tasks/main.yml

| 항목 | 내용 |
|---|---|
| 경로 | [main.yml](../../../../../../srcs/ansible/roles/postgresql_backup/tasks/main.yml) |
| 시그니처 | `ansible.builtin.assert/Validate repository settings` · `ansible.builtin.apt/Install pgBackRest from the configured PostgreSQL package repository` · `ansible.builtin.file/Prepare the pgBackRest configuration directory` · `ansible.builtin.template/Install repository credentials and local database settings` · `ansible.builtin.command/Verify repository access on every potential primary` · `ansible.builtin.template/Install nightly backup program` |
| 파라미터 | `that` · `name` · `state` · `path` · `owner` · `mode` · `src` · `dest` · `group` · `argv` |
| 호출 | `ansible.builtin.assert` · `ansible.builtin.apt` · `ansible.builtin.file` · `ansible.builtin.template` · `pgbackrest.conf.j2` · `ansible.builtin.command` · `run-backup.sh.j2` |
| 기능 | ansible.builtin.assert/Validate repository settings · ansible.builtin.apt/Install pgBackRest from the configured PostgreSQL package repository · ansible.builtin.file/Prepare the pgBackRest configuration directory 등 tasks 구성을 관리한다. |
