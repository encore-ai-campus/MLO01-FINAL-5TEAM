# cloud-inventory.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-inventory.yml](../../../../srcs/ansible/playbooks/cloud-inventory.yml) |
| 시그니처 | `play/Validate the complete Terraform cloud inventory before contacting EC2`, `ansible.builtin.assert/Require the dedicated cloud inventory and its service groups`, `ansible.builtin.assert/Validate the cloud database boundary before any SSH connection`, `ansible.builtin.set_fact/Mark validated cloud database hosts for the shared Patroni checks` |
| 파라미터 | `postgresql_replication_cidrs`, `postgresql_client_cidrs`, `cloud_pg_failback`, `all`, `that`, `fail_msg`, `tags`, `pg_cidrs`, `vm_pg`, `when`, `cloud_pg_validated` |
| 호출 | `cloud_pg_validated`, `play`, `ansible.builtin.assert`, `ansible.builtin.set_fact` |
| 기능 | 전체 cloud 그룹, PostgreSQL과 etcd 각 3대, postgresql-01의 단일 Redis와 사설망 경계를 검사한다. |
