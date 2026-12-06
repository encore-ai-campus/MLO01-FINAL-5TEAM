# postgresql.yml

- 경로 — [ansible/playbooks/postgresql/postgresql.yml](../../../../../srcs/ansible/playbooks/postgresql/postgresql.yml)
- 시그니처 — 전체 구축의 check-mode 제한, etcd 설치와 최초 기동, 기존 etcd 설정 순차 적용
- 파라미터 — `patroni_had_database`, `patroni_loop_wait`, `patroni_current_dynamic`, `patroni_dynamic_config`, `patroni_restart_role`, `patroni_primary_first`
- 호출 — `플레이북 postgresql-preflight.yml`, `플레이북 verify-postgresql.yml`, `etcd/tasks/install.yml`, `etcd/tasks/configure.yml`, `etcd/tasks/start.yml`, `etcd/tasks/record.yml`, `etcd/tasks/apply.yml`, `patroni/tasks/dcs-check.yml`, `postgresql/tasks/install.yml`, `patroni/tasks/install.yml`, `patroni/tasks/configure.yml`, `patroni/tasks/service.yml`, `patroni/tasks/record.yml`, `patroni/tasks/health.yml`, `patroni/tasks/dynamic.yml`, `patroni/tasks/apply.yml`, `patroni/tasks/verify.yml`, `haproxy/tasks/install.yml`, `haproxy/tasks/configure.yml`, `haproxy/tasks/service.yml`
- 기능 — etcd, PostgreSQL·Patroni, HAProxy를 순서대로 구성하고 클러스터를 검증한다. `postgresql_backup_enabled`로 백업을 활성화하면 pgBackRest 자격 증명과 아카이브 설정도 적용한다. [On-Premises 입력](onprem.yml.md) · [백업 진입점](backup.yml.md)
