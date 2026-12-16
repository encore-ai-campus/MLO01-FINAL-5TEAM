# 인프라 라우팅

| 구성 | 소스·설정 파일 | 라우팅 문서 |
|---|---|---|
| SSD 용량 수집 일정 | [`teamstorage.cron`](../../srcs/support/nextcloud/teamstorage.cron) | [경로와 역할](support/nextcloud/teamstorage.cron.md) |
| SSD 표시 앱 정보 | [`teamstorage/appinfo/info.xml`](../../srcs/support/nextcloud/teamstorage/appinfo/info.xml) | [경로와 역할](support/nextcloud/teamstorage/appinfo/info.xml.md) |
| 파일 화면에 SSD 표시 등록 | [`teamstorage/lib/AppInfo/Application.php`](../../srcs/support/nextcloud/teamstorage/lib/AppInfo/Application.php) | [경로와 역할](support/nextcloud/teamstorage/lib/AppInfo/Application.php.md) |
| SSD 측정값 조회 | [`teamstorage/lib/Controller/SpaceController.php`](../../srcs/support/nextcloud/teamstorage/lib/Controller/SpaceController.php) | [경로와 역할](support/nextcloud/teamstorage/lib/Controller/SpaceController.php.md) |
| SSD 사용량 막대 | [`teamstorage/js/sidebar.js`](../../srcs/support/nextcloud/teamstorage/js/sidebar.js) | [경로와 역할](support/nextcloud/teamstorage/js/sidebar.js.md) |
| SSD 막대 모양 | [`teamstorage/css/sidebar.css`](../../srcs/support/nextcloud/teamstorage/css/sidebar.css) | [경로와 역할](support/nextcloud/teamstorage/css/sidebar.css.md) |
| Nextcloud 환경 설정 예제 | [`.env.example`](../../srcs/support/nextcloud/.env.example) | [설정 항목](support/nextcloud/.env.example.md) |
| Docker 이미지 빌드 | [`Dockerfile`](../../srcs/support/compatibility/Dockerfile) | [경로와 역할](support/compatibility/Dockerfile.md) |
| Spark 패키지 목록 | [`requirements.txt`](../../srcs/support/compatibility/requirements.txt) | [경로와 역할](support/compatibility/requirements.txt.md) |
| Airflow 패키지 목록 | [`airflow/requirements.txt`](../../srcs/support/compatibility/airflow/requirements.txt) | [경로와 역할](support/compatibility/airflow/requirements.txt.md) |
| 개발 서비스 정의 | [`compose.yaml`](../../srcs/support/compatibility/compose.yaml) | [경로와 역할](support/compatibility/compose.yaml.md) |
| 통합 검사 서비스 | [`compose.integration.yaml`](../../srcs/support/compatibility/compose.integration.yaml) | [경로와 역할](support/compatibility/compose.integration.yaml.md) |
| pgvector 초기화 | [`init-vector.sql`](../../srcs/support/compatibility/init-vector.sql) | [경로와 역할](support/compatibility/init-vector.sql.md) |
| Spark 기본 설정 | [`spark-defaults.conf`](../../srcs/support/compatibility/spark-defaults.conf) | [경로와 역할](support/compatibility/spark-defaults.conf.md) |
| 기본 호환성 검사 | [`smoke.py`](../../srcs/support/compatibility/smoke.py) | [경로와 역할](support/compatibility/smoke.py.md) |
| 통합 호환성 검사 | [`integration.py`](../../srcs/support/compatibility/integration.py) | [경로와 역할](support/compatibility/integration.py.md) |
| Windows 통합 검사 실행 | [`verify.ps1`](../../srcs/support/compatibility/verify.ps1) | [경로와 역할](support/compatibility/verify.ps1.md) |

## PostgreSQL 운영 Ansible

| 소스·설정 파일 | 라우팅 문서 |
|---|---|
| [ansible/.gitattributes](../../srcs/ansible/.gitattributes) | [경로와 역할](ansible/.gitattributes.md) |
| [ansible/ansible.cfg](../../srcs/ansible/ansible.cfg) | [경로와 역할](ansible/ansible.cfg.md) |
| [ansible/playbooks/postgresql/postgresql-preflight.yml](../../srcs/ansible/playbooks/postgresql/postgresql-preflight.yml) | [경로와 역할](ansible/playbooks/postgresql/postgresql-preflight.yml.md) |
| [ansible/playbooks/postgresql/postgresql.yml](../../srcs/ansible/playbooks/postgresql/postgresql.yml) | [경로와 역할](ansible/playbooks/postgresql/postgresql.yml.md) |
| [ansible/playbooks/postgresql/verify-postgresql.yml](../../srcs/ansible/playbooks/postgresql/verify-postgresql.yml) | [경로와 역할](ansible/playbooks/postgresql/verify-postgresql.yml.md) |
| [ansible/roles/etcd/defaults/main.yml](../../srcs/ansible/roles/etcd/defaults/main.yml) | [경로와 역할](ansible/roles/etcd/defaults/main.yml.md) |
| [ansible/roles/etcd/tasks/apply.yml](../../srcs/ansible/roles/etcd/tasks/apply.yml) | [경로와 역할](ansible/roles/etcd/tasks/apply.yml.md) |
| [ansible/roles/etcd/tasks/configure.yml](../../srcs/ansible/roles/etcd/tasks/configure.yml) | [경로와 역할](ansible/roles/etcd/tasks/configure.yml.md) |
| [ansible/roles/etcd/tasks/health.yml](../../srcs/ansible/roles/etcd/tasks/health.yml) | [경로와 역할](ansible/roles/etcd/tasks/health.yml.md) |
| [ansible/roles/etcd/tasks/inspect.yml](../../srcs/ansible/roles/etcd/tasks/inspect.yml) | [경로와 역할](ansible/roles/etcd/tasks/inspect.yml.md) |
| [ansible/roles/etcd/tasks/install.yml](../../srcs/ansible/roles/etcd/tasks/install.yml) | [경로와 역할](ansible/roles/etcd/tasks/install.yml.md) |
| [ansible/roles/etcd/tasks/main.yml](../../srcs/ansible/roles/etcd/tasks/main.yml) | [경로와 역할](ansible/roles/etcd/tasks/main.yml.md) |
| [ansible/roles/etcd/tasks/prepare.yml](../../srcs/ansible/roles/etcd/tasks/prepare.yml) | [경로와 역할](ansible/roles/etcd/tasks/prepare.yml.md) |
| [ansible/roles/etcd/tasks/record.yml](../../srcs/ansible/roles/etcd/tasks/record.yml) | [경로와 역할](ansible/roles/etcd/tasks/record.yml.md) |
| [ansible/roles/etcd/tasks/start.yml](../../srcs/ansible/roles/etcd/tasks/start.yml) | [경로와 역할](ansible/roles/etcd/tasks/start.yml.md) |
| [ansible/roles/etcd/tasks/validate.yml](../../srcs/ansible/roles/etcd/tasks/validate.yml) | [경로와 역할](ansible/roles/etcd/tasks/validate.yml.md) |
| [ansible/roles/etcd/tasks/verify.yml](../../srcs/ansible/roles/etcd/tasks/verify.yml) | [경로와 역할](ansible/roles/etcd/tasks/verify.yml.md) |
| [ansible/roles/etcd/templates/etcd.service.j2](../../srcs/ansible/roles/etcd/templates/etcd.service.j2) | [경로와 역할](ansible/roles/etcd/templates/etcd.service.j2.md) |
| [ansible/roles/etcd/templates/etcd.yml.j2](../../srcs/ansible/roles/etcd/templates/etcd.yml.j2) | [경로와 역할](ansible/roles/etcd/templates/etcd.yml.j2.md) |
| [ansible/roles/haproxy/defaults/main.yml](../../srcs/ansible/roles/haproxy/defaults/main.yml) | [경로와 역할](ansible/roles/haproxy/defaults/main.yml.md) |
| [ansible/roles/haproxy/tasks/configure.yml](../../srcs/ansible/roles/haproxy/tasks/configure.yml) | [경로와 역할](ansible/roles/haproxy/tasks/configure.yml.md) |
| [ansible/roles/haproxy/tasks/inspect.yml](../../srcs/ansible/roles/haproxy/tasks/inspect.yml) | [경로와 역할](ansible/roles/haproxy/tasks/inspect.yml.md) |
| [ansible/roles/haproxy/tasks/install.yml](../../srcs/ansible/roles/haproxy/tasks/install.yml) | [경로와 역할](ansible/roles/haproxy/tasks/install.yml.md) |
| [ansible/roles/haproxy/tasks/main.yml](../../srcs/ansible/roles/haproxy/tasks/main.yml) | [경로와 역할](ansible/roles/haproxy/tasks/main.yml.md) |
| [ansible/roles/haproxy/tasks/service.yml](../../srcs/ansible/roles/haproxy/tasks/service.yml) | [경로와 역할](ansible/roles/haproxy/tasks/service.yml.md) |
| [ansible/roles/haproxy/tasks/validate.yml](../../srcs/ansible/roles/haproxy/tasks/validate.yml) | [경로와 역할](ansible/roles/haproxy/tasks/validate.yml.md) |
| [ansible/roles/haproxy/tasks/verify.yml](../../srcs/ansible/roles/haproxy/tasks/verify.yml) | [경로와 역할](ansible/roles/haproxy/tasks/verify.yml.md) |
| [ansible/roles/haproxy/templates/haproxy.cfg.j2](../../srcs/ansible/roles/haproxy/templates/haproxy.cfg.j2) | [경로와 역할](ansible/roles/haproxy/templates/haproxy.cfg.j2.md) |
| [ansible/roles/haproxy/templates/haproxy.service.j2](../../srcs/ansible/roles/haproxy/templates/haproxy.service.j2) | [경로와 역할](ansible/roles/haproxy/templates/haproxy.service.j2.md) |
| [ansible/roles/patroni/defaults/main.yml](../../srcs/ansible/roles/patroni/defaults/main.yml) | [경로와 역할](ansible/roles/patroni/defaults/main.yml.md) |
| [ansible/roles/patroni/files/requirements.txt](../../srcs/ansible/roles/patroni/files/requirements.txt) | [경로와 역할](ansible/roles/patroni/files/requirements.txt.md) |
| [ansible/roles/patroni/files/standby-slots-sync](../../srcs/ansible/roles/patroni/files/standby-slots-sync) | [경로와 역할](ansible/roles/patroni/files/standby-slots-sync.md) |
| [ansible/roles/patroni/tasks/apply.yml](../../srcs/ansible/roles/patroni/tasks/apply.yml) | [경로와 역할](ansible/roles/patroni/tasks/apply.yml.md) |
| [ansible/roles/patroni/tasks/configure.yml](../../srcs/ansible/roles/patroni/tasks/configure.yml) | [경로와 역할](ansible/roles/patroni/tasks/configure.yml.md) |
| [ansible/roles/patroni/tasks/dcs-check.yml](../../srcs/ansible/roles/patroni/tasks/dcs-check.yml) | [경로와 역할](ansible/roles/patroni/tasks/dcs-check.yml.md) |
| [ansible/roles/patroni/tasks/dynamic.yml](../../srcs/ansible/roles/patroni/tasks/dynamic.yml) | [경로와 역할](ansible/roles/patroni/tasks/dynamic.yml.md) |
| [ansible/roles/patroni/tasks/health.yml](../../srcs/ansible/roles/patroni/tasks/health.yml) | [경로와 역할](ansible/roles/patroni/tasks/health.yml.md) |
| [ansible/roles/patroni/tasks/inspect.yml](../../srcs/ansible/roles/patroni/tasks/inspect.yml) | [경로와 역할](ansible/roles/patroni/tasks/inspect.yml.md) |
| [ansible/roles/patroni/tasks/install.yml](../../srcs/ansible/roles/patroni/tasks/install.yml) | [경로와 역할](ansible/roles/patroni/tasks/install.yml.md) |
| [ansible/roles/patroni/tasks/prepare.yml](../../srcs/ansible/roles/patroni/tasks/prepare.yml) | [경로와 역할](ansible/roles/patroni/tasks/prepare.yml.md) |
| [ansible/roles/patroni/tasks/record.yml](../../srcs/ansible/roles/patroni/tasks/record.yml) | [경로와 역할](ansible/roles/patroni/tasks/record.yml.md) |
| [ansible/roles/patroni/tasks/service.yml](../../srcs/ansible/roles/patroni/tasks/service.yml) | [경로와 역할](ansible/roles/patroni/tasks/service.yml.md) |
| [ansible/roles/patroni/tasks/validate.yml](../../srcs/ansible/roles/patroni/tasks/validate.yml) | [경로와 역할](ansible/roles/patroni/tasks/validate.yml.md) |
| [ansible/roles/patroni/tasks/verify.yml](../../srcs/ansible/roles/patroni/tasks/verify.yml) | [경로와 역할](ansible/roles/patroni/tasks/verify.yml.md) |
| [ansible/roles/patroni/templates/patroni.service.j2](../../srcs/ansible/roles/patroni/templates/patroni.service.j2) | [경로와 역할](ansible/roles/patroni/templates/patroni.service.j2.md) |
| [ansible/roles/patroni/templates/patroni.yml.j2](../../srcs/ansible/roles/patroni/templates/patroni.yml.j2) | [경로와 역할](ansible/roles/patroni/templates/patroni.yml.j2.md) |
| [ansible/roles/patroni/templates/pg-slotsync.j2](../../srcs/ansible/roles/patroni/templates/pg-slotsync.j2) | [경로와 역할](ansible/roles/patroni/templates/pg-slotsync.j2.md) |
| [ansible/roles/patroni/templates/pg-slotsync.service.j2](../../srcs/ansible/roles/patroni/templates/pg-slotsync.service.j2) | [경로와 역할](ansible/roles/patroni/templates/pg-slotsync.service.j2.md) |
| [ansible/roles/patroni/templates/slotsync.env.j2](../../srcs/ansible/roles/patroni/templates/slotsync.env.j2) | [경로와 역할](ansible/roles/patroni/templates/slotsync.env.j2.md) |
| [ansible/roles/postgresql/defaults/main.yml](../../srcs/ansible/roles/postgresql/defaults/main.yml) | [경로와 역할](ansible/roles/postgresql/defaults/main.yml.md) |
| [ansible/roles/postgresql/tasks/inspect.yml](../../srcs/ansible/roles/postgresql/tasks/inspect.yml) | [경로와 역할](ansible/roles/postgresql/tasks/inspect.yml.md) |
| [ansible/roles/postgresql/tasks/install.yml](../../srcs/ansible/roles/postgresql/tasks/install.yml) | [경로와 역할](ansible/roles/postgresql/tasks/install.yml.md) |
| [ansible/roles/postgresql/tasks/main.yml](../../srcs/ansible/roles/postgresql/tasks/main.yml) | [경로와 역할](ansible/roles/postgresql/tasks/main.yml.md) |
| [ansible/roles/postgresql/tasks/validate.yml](../../srcs/ansible/roles/postgresql/tasks/validate.yml) | [경로와 역할](ansible/roles/postgresql/tasks/validate.yml.md) |
| [submit-recovery.py](../../srcs/kubernetes/redis-consumer/submit-recovery.py) | [경로와 역할](kubernetes/redis-consumer/submit-recovery.py.md) |
| [recovery-db0-cronjob.yaml](../../srcs/kubernetes/redis-consumer/recovery-db0-cronjob.yaml) | [경로와 역할](kubernetes/redis-consumer/recovery-db0-cronjob.yaml.md) |
| [kustomization.yaml](../../srcs/kubernetes/redis-consumer/kustomization.yaml) | [경로와 역할](kubernetes/redis-consumer/kustomization.yaml.md) |
| [redis-db0-recovery.md](../../srcs/kubernetes/redis-consumer/redis-db0-recovery.md) | [경로와 역할](kubernetes/redis-consumer/redis-db0-recovery.md.md) |
