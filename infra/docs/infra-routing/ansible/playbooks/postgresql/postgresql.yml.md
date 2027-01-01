# postgresql.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/postgresql/postgresql.yml](../../../../../srcs/ansible/playbooks/postgresql/postgresql.yml) |
| 시그니처 | `play/전체 구축의 check-mode 제한`, `ansible.builtin.assert/불완전한 초기화 대신 전용 검증 안내`, `ansible.builtin.import_playbook/`, `play/etcd 설치와 최초 기동`, `ansible.builtin.import_role/`, `play/기존 etcd 설정 순차 적용`, `play/PostgreSQL와 Patroni 설치 및 클러스터 기동`, `ansible.builtin.include_role/`, `ansible.builtin.include_role/Bootstrap the preferred cloud member or first VM member only on a fresh cluster`, `ansible.builtin.include_role/Start replicas or reconcile the existing cluster`, `ansible.builtin.pause/모든 노드가 DCS 변경을 읽을 시간 확보`, `play/설정 증감에 맞는 첫 번째 역할 순차 재시작`, `play/설정 증감에 맞는 두 번째 역할 순차 재시작`, `play/PostgreSQL 구축 확인`, `play/HAProxy 설치와 설정 검사`, `play/HAProxy 서비스 순차 적용`, `play/Initialize physical backups and enable scheduled runs` |
| 파라미터 | `cloud_pg_validated`, `postgresql_backup_enabled`, `postgresql:etcd:haproxy`, `that`, `fail_msg`, `etcd`, `become`, `name`, `tasks_from`, `postgresql`, `when`, `seconds`, `patroni_restart_role`, `haproxy` |
| 호출 | `etcd`, `patroni`, `postgresql`, `haproxy`, `postgresql_backup`, `verify-postgresql.yml`, `play`, `ansible.builtin.assert`, `ansible.builtin.import_playbook`, `postgresql-preflight.yml`, `ansible.builtin.import_role`, `ansible.builtin.include_role`, `ansible.builtin.pause` |
| 기능 | 신규 클라우드는 Redis 호스트부터 기동한다. 복제·HAProxy 검증과 선택한 백업 초기화까지 수행한다. |
