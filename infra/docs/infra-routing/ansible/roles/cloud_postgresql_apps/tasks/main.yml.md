# main.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_postgresql_apps/tasks/main.yml](../../../../../../srcs/ansible/roles/cloud_postgresql_apps/tasks/main.yml) |
| 시그니처 | `ansible.builtin.assert/Reject mixed, incomplete or non-Terraform inputs before connecting`, `ansible.builtin.assert/Check Vault inputs for the seven login accounts`, `ansible.builtin.command/Check the three members and reject unmanaged databases or accounts`, `ansible.builtin.assert/Require one primary and two streaming standbys from the same cluster`, `ansible.builtin.import_tasks/`, `ansible.builtin.command/Create only missing managed resources on the current primary`, `ansible.builtin.command/Wait for replicated database owners, grants and vector execution on every member` |
| 파라미터 | `app_logins`, `cloud_db_passwords`, `app_ddl`, `app_member`, `app_runner`, `that`, `fail_msg`, `tags`, `when`, `argv`, `expand_argument_vars`, `members`, `stdin` |
| 호출 | `bootstrap.py`, `package.yml`, `ansible.builtin.assert`, `ansible.builtin.command`, `ansible.builtin.import_tasks` |
| 기능 | 입력과 복제 상태를 확인한 뒤 주 서버에서만 초기화하고 모든 노드에서 결과를 확인한다. |
