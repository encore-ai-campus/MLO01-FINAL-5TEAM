# package.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_postgresql_apps/tasks/package.yml](../../../../../../srcs/ansible/roles/cloud_postgresql_apps/tasks/package.yml) |
| 시그니처 | `ansible.builtin.command/Check the installed extension package on every member`, `ansible.builtin.command/Refuse dependency changes, server upgrades and removals before installing`, `ansible.builtin.apt/Install only the pinned vector package without restarting PostgreSQL`, `ansible.builtin.command/Require vector support on all nodes before enabling the database extension` |
| 파라미터 | `app_vector_package`, `app_vector_version`, `argv`, `expand_argument_vars`, `tags`, `when`, `name`, `state`, `install_recommends`, `fail_on_autoremove`, `policy_rc_d`, `auto_install_module_deps` |
| 호출 | `dpkg-query`, `apt-get`, `psql`, `ansible.builtin.command`, `ansible.builtin.apt` |
| 기능 | 동일한 pgvector 패키지를 3대에 준비하고 다른 패키지 변경을 유발하는 계획은 거부한다. |
