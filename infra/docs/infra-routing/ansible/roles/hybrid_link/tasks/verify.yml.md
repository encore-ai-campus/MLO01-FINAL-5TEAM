# verify.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/tasks/verify.yml](../../../../../../srcs/ansible/roles/hybrid_link/tasks/verify.yml) |
| 시그니처 | `ansible.builtin.uri/Check object storage and MLflow through the tunnel without credentials`, `ansible.builtin.command/Verify a PostgreSQL response via the HAProxy write path` |
| 파라미터 | `url`, `status_code`, `use_proxy`, `use_netrc`, `follow_redirects`, `timeout`, `loop`, `argv` |
| 호출 | `pg_isready`, `ansible.builtin.uri`, `ansible.builtin.command` |
| 기능 | EC2 루프백으로 RustFS·MLflow 상태와 PostgreSQL 응답을 확인한다. |
