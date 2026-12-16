# verify-postgresql.yml

- 경로 — [ansible/playbooks/postgresql/verify-postgresql.yml](../../../../../srcs/ansible/playbooks/postgresql/verify-postgresql.yml)
- 시그니처 — etcd 조회 전용 검사, PostgreSQL 조회 전용 검사, HAProxy 조회 전용 검사
- 파라미터 — `patroni_database_state`, `postgresql_proxy_is_local`, `haproxy_bind_host`, `postgresql_proxy_probe_host`, `postgresql_bin_dir`, `haproxy_advertised_host`, `haproxy_advertised_`, `postgresql_superuser` 외
- 호출 — `플레이북 postgresql-preflight.yml`, `etcd/tasks/verify.yml`, `patroni/tasks/verify.yml`, `haproxy/tasks/verify.yml`
- 기능 — etcd 멤버십, DB 복제와 HAProxy 읽기·쓰기 경로를 조회한다.
