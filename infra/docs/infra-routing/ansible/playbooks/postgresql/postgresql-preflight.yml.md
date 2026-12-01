# postgresql-preflight.yml

- 경로 — [ansible/playbooks/postgresql/postgresql-preflight.yml](../../../../../srcs/ansible/playbooks/postgresql/postgresql-preflight.yml)
- 시그니처 — PostgreSQL 구성의 전체 사전 검사, 기존 DB와 DCS의 식별 관계 사전 확인
- 파라미터 — `patroni_runtime_inspect_only`, `patroni_had_database`
- 호출 — `patroni/tasks/validate.yml`, `etcd/tasks/validate.yml`, `haproxy/tasks/validate.yml`, `etcd/tasks/prepare.yml`, `postgresql/tasks/validate.yml`, `postgresql/tasks/inspect.yml`, `patroni/tasks/prepare.yml`, `patroni/tasks/inspect.yml`, `patroni/tasks/install.yml`, `etcd/tasks/inspect.yml`, `haproxy/tasks/inspect.yml`, `patroni/tasks/dcs-check.yml`
- 기능 — 전체 대상과 기존 클러스터 상태를 변경 전에 검사한다.
