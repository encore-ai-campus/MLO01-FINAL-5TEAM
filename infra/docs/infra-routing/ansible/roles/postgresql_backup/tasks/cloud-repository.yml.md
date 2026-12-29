# cloud-repository.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/postgresql_backup/tasks/cloud-repository.yml](../../../../../../srcs/ansible/roles/postgresql_backup/tasks/cloud-repository.yml) |
| 시그니처 | `ansible.builtin.tempfile/Allocate a private candidate configuration`, `block/Verify S3 access and ownership on every potential primary`, `ansible.builtin.template/Render the AWS configuration without any static credential`, `ansible.builtin.stat/Inspect the existing configuration without reading credentials into logs`, `ansible.builtin.assert/Refuse unreviewed changes to an active repository`, `ansible.builtin.command/Require read access to the dedicated PostgreSQL prefix`, `ansible.builtin.assert/Allow an empty repository or the standard backup and archive directories`, `ansible.builtin.command/Read existing stanza metadata without creating or updating a stanza`, `ansible.builtin.assert/Match the existing team5 stanza to the managed PostgreSQL system identifier`, `ansible.builtin.file/Remove only the candidate file created for this probe` |
| 파라미터 | `backup_candidate`, `backup_current`, `backup_root`, `backup_identity`, `patroni_existing_system_id`, `path`, `state`, `prefix`, `probe`, `src`, `dest`, `owner`, `group`, `mode`, `follow`, `that`, `fail_msg`, `argv`, `when`, `entries` |
| 호출 | `pgbackrest.conf.j2`, `pgbackrest`, `ansible.builtin.tempfile`, `block`, `ansible.builtin.template`, `ansible.builtin.stat`, `ansible.builtin.assert`, `ansible.builtin.command`, `ansible.builtin.file` |
| 기능 | 임시 설정으로 S3 접근 및 기존 DB 식별자를 확인하고 실패 시에도 임시 파일을 제거한다. |
