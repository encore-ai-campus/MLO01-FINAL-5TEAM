# main.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_pg_failback/tasks/main.yml](../../../../../../srcs/ansible/roles/cloud_pg_failback/tasks/main.yml) |
| 시그니처 | `ansible.builtin.assert/Restrict automatic return to validated Terraform cloud database hosts`, `ansible.builtin.slurp/Read managed cluster identity before installing the timer`, `ansible.builtin.assert/Require one managed system and the expected local identity`, `ansible.builtin.copy/Install cloud return controller and systemd units`, `ansible.builtin.copy/Pin local identity, inventory membership and the Redis host`, `ansible.builtin.stat/Check for installed timer even when disabling automatic return`, `ansible.builtin.systemd_service/Enable automatic return or suspend future evaluations` |
| 파라미터 | `cloud_pg_validated`, `cloud_pg_failback`, `cloud_pg_stable_seconds`, `cloud_pg_cooldown_seconds`, `postgresql_backup_enabled`, `that`, `tags`, `src`, `when`, `identity`, `dest`, `owner`, `mode`, `loop`, `policy`, `content`, `path`, `daemon_reload`, `name`, `enabled`, `state` |
| 호출 | `systemd`, `failback.py`, `ansible.builtin.assert`, `ansible.builtin.slurp`, `ansible.builtin.copy`, `{{ item.src }}`, `ansible.builtin.stat`, `ansible.builtin.systemd_service` |
| 기능 | 관리 기록의 클러스터 식별자를 대조한 뒤 멤버와 Redis 선호 서버를 설정하고 타이머를 켜거나 중지한다. |
