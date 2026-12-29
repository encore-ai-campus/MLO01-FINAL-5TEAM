# main.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/postgresql_backup/tasks/main.yml](../../../../../../srcs/ansible/roles/postgresql_backup/tasks/main.yml) |
| 시그니처 | `ansible.builtin.import_tasks/Validate cloud settings even when using the general database playbook`, `ansible.builtin.assert/Only add AWS backups to an existing managed PostgreSQL cluster`, `ansible.builtin.assert/Validate repository settings`, `ansible.builtin.apt/Install pgBackRest from the configured PostgreSQL package repository`, `ansible.builtin.file/Prepare the pgBackRest configuration directory`, `ansible.builtin.include_tasks/Check the AWS repository identity before changing local configuration`, `ansible.builtin.template/Install repository credentials and local database settings`, `ansible.builtin.command/Verify repository access on every potential primary`, `ansible.builtin.template/Install nightly backup program` |
| 파라미터 | `cloud_pg_validated`, `patroni_existing_system_id`, `postgresql_backup_enabled`, `backup_s3_endpoint`, `backup_s3_bucket`, `when`, `that`, `fail_msg`, `name`, `state`, `path`, `owner`, `mode`, `src`, `dest`, `group`, `argv` |
| 호출 | `cloud-contract.yml`, `cloud-repository.yml`, `pgbackrest.conf.j2`, `run-backup.sh.j2`, `pgbackrest`, `ansible.builtin.import_tasks`, `ansible.builtin.assert`, `ansible.builtin.apt`, `ansible.builtin.file`, `ansible.builtin.include_tasks`, `ansible.builtin.template`, `ansible.builtin.command` |
| 기능 | 기존 VM 자격 증명 또는 AWS 전용 역할을 확인한 뒤 저장소와 백업 프로그램을 준비한다. |
