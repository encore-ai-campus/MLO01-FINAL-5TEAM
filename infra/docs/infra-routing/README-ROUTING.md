# 인프라 소스 파일별 안내

설치 순서는 [배포와 운영](../../README.md#배포와-운영)에서 확인합니다. 아래 표는 변경할 매니페스트나 플레이북을 찾을 때 사용합니다.

| 구성 | 소스·설정 파일 | 라우팅 문서 |
|---|---|---|
| GitOps main 이미지 갱신 | [gitops_main.py](../../srcs/kubernetes/ci-cd/argocd/gitops_main.py) | [입력과 동작](kubernetes/ci-cd/argocd/gitops_main.py.md) |
| GitOps main 이미지 갱신 | [test_gitops_main.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_gitops_main.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_gitops_main.py.md) |
| GitOps main 전환 | [gitops-main.yaml](../../srcs/kubernetes/ci-cd/argocd/gitops-main.yaml) | [입력과 동작](kubernetes/ci-cd/argocd/gitops-main.yaml.md) |
| GitOps 배포 변경안 | [gitops.py](../../srcs/kubernetes/ci-cd/argocd/gitops.py) | [입력과 동작](kubernetes/ci-cd/argocd/gitops.py.md) |
| GitOps 변경안 회귀 검사 | [test_gitops.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_gitops.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_gitops.py.md) |
| 중지된 SparkApplication 이미지 준비 | [operator_cd.py](../../srcs/kubernetes/ci-cd/argocd/operator_cd.py) | [입력과 동작](kubernetes/ci-cd/argocd/operator_cd.py.md) |
| SparkApplication 배포 회귀 검사 | [test_operator_cd.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_operator_cd.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_operator_cd.py.md) |
| SparkApplication 공통 리소스 | [Kustomization](../../srcs/kubernetes/spark-operator/streaming/Kustomization) | [입력과 동작](kubernetes/spark-operator/streaming/Kustomization.md) |
| 서비스별 성공 버전 저장 | [success.py](../../srcs/kubernetes/ci-cd/dispatcher/success.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/success.py.md) |
| 서비스별 성공 이력 회귀 검사 | [test_success.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_success.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_success.py.md) |
| Jenkins CD 영속 기록 에이전트 | [cd-agent.yaml](../../srcs/kubernetes/ci-cd/dispatcher/cd-agent.yaml) | [입력과 동작](kubernetes/ci-cd/dispatcher/cd-agent.yaml.md) |
| CI·CD 성공 기록 전용 볼륨 | [success-volumes.yaml](../../srcs/kubernetes/ci-cd/dispatcher/success-volumes.yaml) | [입력과 동작](kubernetes/ci-cd/dispatcher/success-volumes.yaml.md) |
| 서비스별 복구 버전 선택 | [recovery.py](../../srcs/kubernetes/ci-cd/dispatcher/recovery.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/recovery.py.md) |
| 성공 버전 선택 회귀 검사 | [test_recovery.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_recovery.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_recovery.py.md) |
| 수동 재빌드 잡 | [Jenkinsfile](../../srcs/kubernetes/ci-cd/dispatcher/rebuild/Jenkinsfile) | [입력과 동작](kubernetes/ci-cd/dispatcher/rebuild/Jenkinsfile.md) |
| 재빌드 기록 조회 파드 | [agent.yaml](../../srcs/kubernetes/ci-cd/dispatcher/rebuild/agent.yaml) | [입력과 동작](kubernetes/ci-cd/dispatcher/rebuild/agent.yaml.md) |
| Discord 배포 승인 | [discord_approval.py](../../srcs/kubernetes/ci-cd/argocd/discord_approval.py) | [입력과 동작](kubernetes/ci-cd/argocd/discord_approval.py.md) |
| GitOps 설정 검토 회귀 검사 | [test_config_review.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_config_review.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_config_review.py.md) |
| GitOps 설정 검토 잡 | [Jenkinsfile](../../srcs/kubernetes/ci-cd/argocd/config-review/Jenkinsfile) | [입력과 동작](kubernetes/ci-cd/argocd/config-review/Jenkinsfile.md) |
| GitOps 설정 검증 | [config_review.py](../../srcs/kubernetes/ci-cd/argocd/config_review.py) | [입력과 동작](kubernetes/ci-cd/argocd/config_review.py.md) |
| 외부 참조 회귀 검사 | [test_external_refs.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_external_refs.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_external_refs.py.md) |
| 외부 설정 참조 검사 | [external_refs.py](../../srcs/kubernetes/ci-cd/argocd/external_refs.py) | [입력과 동작](kubernetes/ci-cd/argocd/external_refs.py.md) |
| 설정 배포 및 복구 검사 | [test_config_release.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_config_release.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_config_release.py.md) |
| 승인된 GitOps 설정 반영 | [config_release.py](../../srcs/kubernetes/ci-cd/argocd/config_release.py) | [입력과 동작](kubernetes/ci-cd/argocd/config_release.py.md) |
| 배포 승인 회귀 검사 | [test_discord_approval.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_discord_approval.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_discord_approval.py.md) |
| Discord 승인 의존성 | [requirements-discord.txt](../../srcs/kubernetes/ci-cd/argocd/requirements-discord.txt) | [입력과 동작](kubernetes/ci-cd/argocd/requirements-discord.txt.md) |
| Discord 배포 결과 알림 | [notify_cd.py](../../srcs/kubernetes/ci-cd/argocd/notify_cd.py) | [입력과 동작](kubernetes/ci-cd/argocd/notify_cd.py.md) |
| 배포 결과 알림 회귀 검사 | [test_notify_cd.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_notify_cd.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_notify_cd.py.md) |
| 프론트 컨테이너 이미지 검증 정책 | [container-policy.json](../../srcs/kubernetes/ci-cd/argocd/container-policy.json) | [입력과 동작](kubernetes/ci-cd/argocd/container-policy.json.md) |
| 웹 장애 대응 배포 회귀 검사 | [test_web_failover_release.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_web_failover_release.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_web_failover_release.py.md) |
| Cloudflare 터널 Argo CD 앱 | [cloudflared.yaml](../../srcs/kubernetes/ci-cd/argocd/apps/cloudflared.yaml) | [입력과 동작](kubernetes/ci-cd/argocd/apps/cloudflared.yaml.md) |
| Jenkins 배포 단계 | [Jenkinsfile](../../srcs/kubernetes/ci-cd/argocd/Jenkinsfile) | [입력과 동작](kubernetes/ci-cd/argocd/Jenkinsfile.md) |
| Argo CD 동기화 | [deploy-image.sh](../../srcs/kubernetes/ci-cd/argocd/deploy-image.sh) | [입력과 동작](kubernetes/ci-cd/argocd/deploy-image.sh.md) |
| 배포 중 작업 생성 제한 | [release-lock.yaml](../../srcs/kubernetes/ci-cd/argocd/release-lock.yaml) | [입력과 동작](kubernetes/ci-cd/argocd/release-lock.yaml.md) |
| 서비스별 배포 허용·대기·차단 | [deployment_policy.py](../../srcs/kubernetes/ci-cd/argocd/deployment_policy.py) | [입력과 동작](kubernetes/ci-cd/argocd/deployment_policy.py.md) |
| 배포 직전 작업 상태 확인 | [policy_checks.py](../../srcs/kubernetes/ci-cd/argocd/policy_checks.py) | [입력과 동작](kubernetes/ci-cd/argocd/policy_checks.py.md) |
| 서비스 작업 상태 읽기 | [activity_probe.py](../../srcs/kubernetes/ci-cd/argocd/activity_probe.py) | [입력과 동작](kubernetes/ci-cd/argocd/activity_probe.py.md) |
| 서비스별 배포 정책 회귀 검사 | [test_deployment_policy.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_deployment_policy.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_deployment_policy.py.md) |
| 서비스별 배포 잠금 범위 | [release_lock.py](../../srcs/kubernetes/ci-cd/argocd/release_lock.py) | [입력과 동작](kubernetes/ci-cd/argocd/release_lock.py.md) |
| 대기 배포 후보 저장과 재검사 | [pending_cd.py](../../srcs/kubernetes/ci-cd/argocd/pending_cd.py) | [입력과 동작](kubernetes/ci-cd/argocd/pending_cd.py.md) |
| 대기 배포 후보 재검사 회귀 검사 | [test_pending_cd.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_pending_cd.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_pending_cd.py.md) |
| 워커 교체 전 작업 마무리 | [worker_drain.py](../../srcs/kubernetes/ci-cd/argocd/worker_drain.py) | [입력과 동작](kubernetes/ci-cd/argocd/worker_drain.py.md) |
| 워커 작업 마무리 회귀 검사 | [test_worker_drain.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_worker_drain.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_worker_drain.py.md) |
| 스트리밍 교체 검증 환경 | [compose.yaml](../../srcs/support/stream-release/compose.yaml) | [입력과 동작](support/stream-release/compose.yaml.md) |
| 교체 후 스트리밍 적재 검증 | [verify_resume.py](../../srcs/support/stream-release/verify_resume.py) | [입력과 동작](support/stream-release/verify_resume.py.md) |
| 배포 검증과 복구 | [rollout.py](../../srcs/kubernetes/ci-cd/argocd/rollout.py) | [입력과 동작](kubernetes/ci-cd/argocd/rollout.py.md) |
| 파드 응답 검사 | [service_probe.py](../../srcs/kubernetes/ci-cd/argocd/service_probe.py) | [입력과 동작](kubernetes/ci-cd/argocd/service_probe.py.md) |
| 재생 Job 생성 | [start.py](../../srcs/kubernetes/replay/start.py) | [입력과 동작](kubernetes/replay/start.py.md) |
| 이미지 릴리스 회귀 검사 | [test_image_release.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_image_release.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_image_release.py.md) |
| 배포 복구 회귀 검사 | [test_rollout.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_rollout.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_rollout.py.md) |
| CI/CD 빌드·배포 계획 회귀 검사 | [test_plan_regression.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_plan_regression.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_plan_regression.py.md) |
| On-Premises Inventory | [hosts.yml](../../srcs/ansible/inventories/onprem/hosts.yml) | [호스트와 서비스 그룹](ansible/inventories/onprem/hosts.yml.md) |
| Discord CI 요약 | [notify_ci.py](../../srcs/kubernetes/ci-cd/dispatcher/notify_ci.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/notify_ci.py.md) |
| CI 알림 회귀 검사 | [test_notify_ci.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_notify_ci.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_notify_ci.py.md) |
| 통합 CI와 배포 후보 생성 | [Jenkinsfile](../../srcs/kubernetes/ci-cd/dispatcher/Jenkinsfile) | [입력과 동작](kubernetes/ci-cd/dispatcher/Jenkinsfile.md) |
| Spark Operator 검증과 이미지 후보 | [operator_ci.py](../../srcs/kubernetes/ci-cd/dispatcher/operator_ci.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/operator_ci.py.md) |
| Spark Operator 이미지 회귀 검사 | [test_operator_ci.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_operator_ci.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_operator_ci.py.md) |
| On-Premises 통합 배포 | [onprem.yml](../../srcs/ansible/playbooks/onprem.yml) | [실행 순서와 입력](ansible/playbooks/onprem.yml.md) |
| VM 접속·사양 점검 | [preflight.yml](../../srcs/ansible/playbooks/preflight.yml) | [점검 항목과 허용 오차](ansible/playbooks/preflight.yml.md) |
| 쇼핑몰 시연용 Quick Tunnel | [deployment.yaml](../../srcs/kubernetes/cloudflared/deployment.yaml) | [연결 대상과 임시 주소](kubernetes/cloudflared/deployment.yaml.md) |
| 쇼핑몰 프론트 Service | [service.yaml](../../srcs/kubernetes/frontend/service.yaml) | [파드 선택 라벨과 포트](kubernetes/frontend/service.yaml.md) |
| 장바구니 워커 | [deployment.yaml](../../srcs/kubernetes/cart-worker/deployment.yaml) | [실행 명령과 자원](kubernetes/cart-worker/deployment.yaml.md) |
| FastAPI 백엔드 Service | [service.yaml](../../srcs/kubernetes/backend/service.yaml) | [Django 연결 주소와 파드 선택 라벨](kubernetes/backend/service.yaml.md) |
| FastAPI 백엔드 Deployment | [deployment.yaml](../../srcs/kubernetes/backend/deployment.yaml) | [자원·인증·모델 경로](kubernetes/backend/deployment.yaml.md) |
| 구매 전환 모델 공유 볼륨 요청 | [conversion-models-pvc.yaml](../../srcs/kubernetes/onprem/conversion-models-pvc.yaml) | [On-Premises PV 연결과 확인](../kubernetes/serving.md#fastapi-백엔드-배포) |
| FastAPI CPU 자동 확장 | [hpa.yaml](../../srcs/kubernetes/backend/hpa.yaml) | [대상과 확장 범위](kubernetes/backend/hpa.yaml.md) |
| 공용 Metrics Server | [components.yaml](../../srcs/kubernetes/metrics-server/components.yaml) | [수집 경로와 할당량](kubernetes/metrics-server/components.yaml.md) |
| Prometheus | [components.yaml](../../srcs/kubernetes/prometheus/components.yaml) | [워커 파드 CPU·메모리 수집](kubernetes/prometheus/components.yaml.md) |
| Process Exporter | [components.yaml](../../srcs/kubernetes/process-exporter/components.yaml) | [워커별 프로세스 CPU·RSS](kubernetes/process-exporter/components.yaml.md) |
| Grafana | [components.yaml](../../srcs/kubernetes/grafana/components.yaml) · [대시보드 JSON](../../srcs/kubernetes/grafana/dashboards/) | [데이터 소스와 대시보드 배포](kubernetes/grafana/components.yaml.md) |
| Kubernetes 파드 라벨 | [kube-state-metrics.yaml](../../srcs/kubernetes/prometheus/kube-state-metrics.yaml) | [파드 지표와 메타데이터 연결](../kubernetes/monitoring.md#워커-파드-사용량-기록) |
| 실시간 Spark 자원 | [resources.yaml](../../srcs/kubernetes/spark/resources.yaml) | [드라이버·실행기 요청량](kubernetes/spark/resources.yaml.md) |
| 수동 이벤트 재생 | [job.yaml](../../srcs/kubernetes/replay/job.yaml) | [Parquet 입력과 Kafka 원본 토픽 발행](kubernetes/replay/job.yaml.md) |
| Spark 행동 판정 | [decision.yaml](../../srcs/kubernetes/spark/decision.yaml) | [원본 Kafka 토픽 판정과 정제 토픽 발행](kubernetes/spark/decision.yaml.md) |
| Kafka → Redis 컨슈머 | [deployment.yaml](../../srcs/kubernetes/redis-consumer/deployment.yaml) | [재생 피처 반영과 오프셋](kubernetes/redis-consumer/deployment.yaml.md) |
| Redis 복구 리소스 구성 | [kustomization.yaml](../../srcs/kubernetes/redis-consumer/kustomization.yaml) | [컨슈머·복구 리소스와 스크립트 ConfigMap](kubernetes/redis-consumer/kustomization.yaml.md) |
| Redis DB 0 복구 점검 | [recovery-db0-cronjob.yaml](../../srcs/kubernetes/redis-consumer/recovery-db0-cronjob.yaml) | [매분 확인하는 파드와 복구 전용 Job](kubernetes/redis-consumer/recovery-db0-cronjob.yaml.md) |
| Redis 복구 Job 제출 | [submit-recovery.py](../../srcs/kubernetes/redis-consumer/submit-recovery.py) | [승인 계획 검증과 중복 제출 방지](kubernetes/redis-consumer/submit-recovery.py.md) |
| Redis DB 0 복구 절차 | [redis-db0-recovery.md](../../srcs/kubernetes/redis-consumer/redis-db0-recovery.md) | [복구 조건·권한과 재시도](kubernetes/redis-consumer/redis-db0-recovery.md.md) |
| Kafka → Delta 적재 | [deployment.yaml](../../srcs/kubernetes/delta/deployment.yaml) | [드라이버·실행기와 입력 토픽](kubernetes/delta/deployment.yaml.md) |
| Delta 저장 경로 | [storage.yaml](../../srcs/kubernetes/delta/storage.yaml) | [RustFS 버킷과 S3A 설정](kubernetes/delta/storage.yaml.md) |
| Delta 이미지 | [Dockerfile](../../srcs/kubernetes/delta/Dockerfile) | [Spark Kubernetes 실행 환경](kubernetes/delta/Dockerfile.md) |
| 재생 하루 마감 | [job.yaml](../../srcs/kubernetes/day-close/job.yaml) | [실행 입력과 단계별 자원](kubernetes/day-close/job.yaml.md) |
| 일 마감 실행 | [실행 파일](../../srcs/kubernetes/day-close/run.py) | [품질 검사·집계·게시 호출](kubernetes/day-close/run.py.md) |
| 일 마감 이미지 | [Dockerfile](../../srcs/kubernetes/day-close/Dockerfile) | [data09 코드와 Spark 의존성](kubernetes/day-close/Dockerfile.md) |
| Airflow 서버 | [components.yaml](../../srcs/kubernetes/airflow/components.yaml) | [서버·서비스와 외부 연결](kubernetes/airflow/components.yaml.md) |
| Airflow DAG 등록 | [kustomization.yaml](../../srcs/kubernetes/airflow/kustomization.yaml) | [DAG와 학습 워커 버전](kubernetes/airflow/kustomization.yaml.md) |
| Airflow 태스크 파드 | [executor.yaml](../../srcs/kubernetes/airflow/executor.yaml) | [스케줄러 권한과 워커 템플릿](kubernetes/airflow/executor.yaml.md) |
| Airflow 학습 이미지 릴리스 | [worker-release.yaml](../../srcs/kubernetes/airflow/worker-release.yaml) | [이미지 digest와 소스 커밋](kubernetes/airflow/worker-release.yaml.md) |
| Airflow 이미지 | [Dockerfile](../../srcs/kubernetes/airflow/Dockerfile) | [KubernetesExecutor 공급자](kubernetes/airflow/Dockerfile.md) |
| MLflow 추적 서버 | [components.yaml](../../srcs/kubernetes/mlflow/components.yaml) | [내부 Service·PostgreSQL·RustFS 연결](kubernetes/mlflow/components.yaml.md) |
| Delta 테이블 분류 | [table-paths.patch](../../srcs/kubernetes/delta/table-paths.patch) | [테이블별 저장 위치 선택](kubernetes/delta/table-paths.patch.md) |
| RustFS Delta 권한 | [delta-layer-access.json](../../srcs/support/rustfs/delta-layer-access.json) | [Bronze·Gold 접두 경로](support/rustfs/delta-layer-access.json.md) |
| 쇼핑몰 프론트 Deployment | [deployment.yaml](../../srcs/kubernetes/frontend/deployment.yaml) | [컨테이너와 준비 상태](kubernetes/frontend/deployment.yaml.md) |
| 프론트 CPU 자동 확장 | [hpa.yaml](../../srcs/kubernetes/frontend/hpa.yaml) | [대상과 확장 범위](kubernetes/frontend/hpa.yaml.md) |
| 프론트 Nginx 설정 | [nginx-config.yaml](../../srcs/kubernetes/frontend/nginx-config.yaml) | [정적 파일과 Django 경로](kubernetes/frontend/nginx-config.yaml.md) |
| SSD 용량 수집 일정 | [teamstorage.cron](../../srcs/support/nextcloud/teamstorage.cron) | [경로와 역할](support/nextcloud/teamstorage.cron.md) |
| SSD 표시 앱 정보 | [`teamstorage/appinfo/info.xml`](../../srcs/support/nextcloud/teamstorage/appinfo/info.xml) | [경로와 역할](support/nextcloud/teamstorage/appinfo/info.xml.md) |
| 파일 화면에 SSD 표시 등록 | [`teamstorage/lib/AppInfo/Application.php`](../../srcs/support/nextcloud/teamstorage/lib/AppInfo/Application.php) | [경로와 역할](support/nextcloud/teamstorage/lib/AppInfo/Application.php.md) |
| SSD 측정값 조회 | [`teamstorage/lib/Controller/SpaceController.php`](../../srcs/support/nextcloud/teamstorage/lib/Controller/SpaceController.php) | [경로와 역할](support/nextcloud/teamstorage/lib/Controller/SpaceController.php.md) |
| SSD 사용량 막대 | [`teamstorage/js/sidebar.js`](../../srcs/support/nextcloud/teamstorage/js/sidebar.js) | [경로와 역할](support/nextcloud/teamstorage/js/sidebar.js.md) |
| SSD 막대 모양 | [`teamstorage/css/sidebar.css`](../../srcs/support/nextcloud/teamstorage/css/sidebar.css) | [경로와 역할](support/nextcloud/teamstorage/css/sidebar.css.md) |
| Nextcloud 환경 설정 예제 | [`.env.example`](../../srcs/support/nextcloud/.env.example) | [설정 항목](support/nextcloud/.env.example.md) |
| Docker 이미지 빌드 | [`Dockerfile`](../../srcs/support/compatibility/Dockerfile) | [경로와 역할](support/compatibility/Dockerfile.md) |
| Spark 패키지 목록 | [requirements.txt](../../srcs/support/compatibility/requirements.txt) | [경로와 역할](support/compatibility/requirements.txt.md) |
| Airflow 패키지 목록 | [`airflow/requirements.txt`](../../srcs/support/compatibility/airflow/requirements.txt) | [경로와 역할](support/compatibility/airflow/requirements.txt.md) |
| 개발 서비스 정의 | [compose.yaml](../../srcs/support/compatibility/compose.yaml) | [경로와 역할](support/compatibility/compose.yaml.md) |
| 통합 검사 서비스 | [compose.integration.yaml](../../srcs/support/compatibility/compose.integration.yaml) | [경로와 역할](support/compatibility/compose.integration.yaml.md) |
| pgvector 초기화 | [`init-vector.sql`](../../srcs/support/compatibility/init-vector.sql) | [경로와 역할](support/compatibility/init-vector.sql.md) |
| Spark 기본 설정 | [`spark-defaults.conf`](../../srcs/support/compatibility/spark-defaults.conf) | [경로와 역할](support/compatibility/spark-defaults.conf.md) |
| 기본 호환성 검사 | [smoke.py](../../srcs/support/compatibility/smoke.py) | [경로와 역할](support/compatibility/smoke.py.md) |
| 통합 호환성 검사 | [integration.py](../../srcs/support/compatibility/integration.py) | [경로와 역할](support/compatibility/integration.py.md) |
| Windows 통합 검사 실행 | [verify.ps1](../../srcs/support/compatibility/verify.ps1) | [경로와 역할](support/compatibility/verify.ps1.md) |

## PostgreSQL 운영 Ansible

| 소스·설정 파일 | 라우팅 문서 |
|---|---|
| [DB 전용 배포 진입점](../../srcs/ansible/playbooks/postgresql/onprem.yml) | [자격 증명 입력과 클러스터 구성](ansible/playbooks/postgresql/onprem.yml.md) |
| [선택형 백업 플레이북](../../srcs/ansible/playbooks/postgresql/backup.yml) · [환경 변수 예시](../../srcs/ansible/inventories/onprem/backup-vars.example.yml) | [pgBackRest 구성과 첫 백업](ansible/playbooks/postgresql/backup.yml.md) |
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

### PostgreSQL 백업과 RustFS

| 작업 | 소스 파일 |
|---|---|
| 백업 패키지 설치와 저장소 설정 | [설치](../../srcs/ansible/roles/postgresql_backup/tasks/main.yml) · [pgBackRest 설정](../../srcs/ansible/roles/postgresql_backup/templates/pgbackrest.conf.j2) |
| 주 DB에서 WAL 아카이브와 초기 백업 확인 | [활성화 태스크](../../srcs/ansible/roles/postgresql_backup/tasks/activate.yml) |
| 자정에 주 DB에서 예약 백업 실행 | [타이머](../../srcs/ansible/roles/postgresql_backup/files/team5-pg-backup.timer) · [서비스](../../srcs/ansible/roles/postgresql_backup/files/team5-pg-backup.service) · [일요일 전체·그 외 증분 백업](../../srcs/ansible/roles/postgresql_backup/templates/run-backup.sh.j2) |
| RustFS와 백업 전용 HTTPS 엔드포인트 기동 | [기본 Compose](../../srcs/support/rustfs/compose.yaml) · [TLS 추가 설정](../../srcs/support/rustfs/compose.backup-tls.yaml) · [Nginx 설정](../../srcs/support/rustfs/backup-s3.conf) · [저장소 운영 안내](../support/rustfs/README.md) |

## Kafka와 Redis VM 배포

| 소스 | 문서 |
|---|---|
| [ansible/playbooks/kafka.yml](../../srcs/ansible/playbooks/kafka.yml) | [Kafka 클러스터 배포](ansible/playbooks/kafka.yml.md) |
| [ansible/playbooks/redis.yml](../../srcs/ansible/playbooks/redis.yml) | [단일 Redis 배포](ansible/playbooks/redis.yml.md) |
| [ansible/playbooks/verify-kafka.yml](../../srcs/ansible/playbooks/verify-kafka.yml) | [Kafka 발행·소비 검증](ansible/playbooks/verify-kafka.yml.md) |
| [ansible/roles/kafka/defaults/main.yml](../../srcs/ansible/roles/kafka/defaults/main.yml) | [Kafka 배포판](ansible/roles/kafka/defaults/main.yml.md) |
| [ansible/roles/kafka/files/format-storage.sh](../../srcs/ansible/roles/kafka/files/format-storage.sh) | [Kafka 저장소 초기화](ansible/roles/kafka/files/format-storage.sh.md) |
| [ansible/roles/kafka/files/verify-messaging.sh](../../srcs/ansible/roles/kafka/files/verify-messaging.sh) | [Kafka 메시지 왕복 검증](ansible/roles/kafka/files/verify-messaging.sh.md) |
| [ansible/roles/kafka/tasks/health.yml](../../srcs/ansible/roles/kafka/tasks/health.yml) | [Kafka 브로커 상태 확인](ansible/roles/kafka/tasks/health.yml.md) |
| [ansible/roles/kafka/tasks/main.yml](../../srcs/ansible/roles/kafka/tasks/main.yml) | [Kafka 설치 태스크](ansible/roles/kafka/tasks/main.yml.md) |
| [ansible/roles/kafka/tasks/refresh.yml](../../srcs/ansible/roles/kafka/tasks/refresh.yml) | [Kafka 순차 재시작](ansible/roles/kafka/tasks/refresh.yml.md) |
| [ansible/roles/kafka/tasks/smoke.yml](../../srcs/ansible/roles/kafka/tasks/smoke.yml) | [Kafka 메시지 검증 태스크](ansible/roles/kafka/tasks/smoke.yml.md) |
| [ansible/roles/kafka/templates/kafka.service.j2](../../srcs/ansible/roles/kafka/templates/kafka.service.j2) | [Kafka systemd 서비스](ansible/roles/kafka/templates/kafka.service.j2.md) |
| [ansible/roles/kafka/templates/server.properties.j2](../../srcs/ansible/roles/kafka/templates/server.properties.j2) | [Kafka 브로커 설정](ansible/roles/kafka/templates/server.properties.j2.md) |
| [ansible/roles/redis/defaults/main.yml](../../srcs/ansible/roles/redis/defaults/main.yml) | [Redis 기본 설치 변수](ansible/roles/redis/defaults/main.yml.md) |
| [ansible/roles/redis/tasks/main.yml](../../srcs/ansible/roles/redis/tasks/main.yml) | [Redis 설치 태스크](ansible/roles/redis/tasks/main.yml.md) |
| [ansible/roles/redis/templates/redis.conf.j2](../../srcs/ansible/roles/redis/templates/redis.conf.j2) | [단일 Redis 서버 설정](ansible/roles/redis/templates/redis.conf.j2.md) |

## Kubernetes 클러스터와 컨트롤 플레인 Docker

| 소스 | 문서 |
|---|---|
| [ansible/playbooks/kubernetes.yml](../../srcs/ansible/playbooks/kubernetes.yml) | [Kubernetes 클러스터 배포](ansible/playbooks/kubernetes.yml.md) |
| [ansible/playbooks/kubernetes-node-monitor.yml](../../srcs/ansible/playbooks/kubernetes-node-monitor.yml) | [Kubernetes 노드 장애 감지](ansible/playbooks/kubernetes-node-monitor.yml.md) |
| [ansible/roles/kubernetes/defaults/main.yml](../../srcs/ansible/roles/kubernetes/defaults/main.yml) | [Kubernetes 기본 버전과 네트워크 대역](ansible/roles/kubernetes/defaults/main.yml.md) |
| [ansible/roles/kubernetes/tasks/validate.yml](../../srcs/ansible/roles/kubernetes/tasks/validate.yml) | [대상 노드와 네트워크 대역 검사](ansible/roles/kubernetes/tasks/validate.yml.md) |
| [ansible/roles/kubernetes/tasks/inspect.yml](../../srcs/ansible/roles/kubernetes/tasks/inspect.yml) | [기존 클러스터 식별](ansible/roles/kubernetes/tasks/inspect.yml.md) |
| [ansible/roles/kubernetes/tasks/prepare.yml](../../srcs/ansible/roles/kubernetes/tasks/prepare.yml) | [Ubuntu 노드 공통 준비](ansible/roles/kubernetes/tasks/prepare.yml.md) |
| [ansible/roles/kubernetes/tasks/docker.yml](../../srcs/ansible/roles/kubernetes/tasks/docker.yml) | [컨트롤 플레인의 Docker Engine](ansible/roles/kubernetes/tasks/docker.yml.md) |
| [ansible/roles/kubernetes/templates/containerd.toml.j2](../../srcs/ansible/roles/kubernetes/templates/containerd.toml.j2) | [Kubernetes용 containerd 설정](ansible/roles/kubernetes/templates/containerd.toml.j2.md) |
| [ansible/roles/kubernetes/tasks/controlplane.yml](../../srcs/ansible/roles/kubernetes/tasks/controlplane.yml) | [kubeadm 컨트롤 플레인 초기화](ansible/roles/kubernetes/tasks/controlplane.yml.md) |
| [ansible/roles/kubernetes/tasks/calico.yml](../../srcs/ansible/roles/kubernetes/tasks/calico.yml) | [Calico 설치](ansible/roles/kubernetes/tasks/calico.yml.md) |
| [ansible/roles/kubernetes/templates/calico-installation.yml.j2](../../srcs/ansible/roles/kubernetes/templates/calico-installation.yml.j2) | [Calico 네트워크 설정](ansible/roles/kubernetes/templates/calico-installation.yml.j2.md) |
| [ansible/roles/kubernetes/tasks/workers.yml](../../srcs/ansible/roles/kubernetes/tasks/workers.yml) | [워커 가입](ansible/roles/kubernetes/tasks/workers.yml.md) |
| [ansible/roles/kubernetes/tasks/verify.yml](../../srcs/ansible/roles/kubernetes/tasks/verify.yml) | [노드 Ready와 워커 할당량 확인](ansible/roles/kubernetes/tasks/verify.yml.md) |
| [kubernetes/ci-cd/argocd/release.py](../../srcs/kubernetes/ci-cd/argocd/release.py) | [입력과 참조](kubernetes/ci-cd/argocd/release.py.md) |
| [kubernetes/ci-cd/argocd/retraining_guard.py](../../srcs/kubernetes/ci-cd/argocd/retraining_guard.py) | [입력과 참조](kubernetes/ci-cd/argocd/retraining_guard.py.md) |
| [kubernetes/ci-cd/argocd/stream_probe.py](../../srcs/kubernetes/ci-cd/argocd/stream_probe.py) | [입력과 참조](kubernetes/ci-cd/argocd/stream_probe.py.md) |
| [kubernetes/ci-cd/dispatcher/ci.py](../../srcs/kubernetes/ci-cd/dispatcher/ci.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/ci.py.md) |
| [kubernetes/ci-cd/dispatcher/batch-agent.yaml](../../srcs/kubernetes/ci-cd/dispatcher/batch-agent.yaml) | [입력과 참조](kubernetes/ci-cd/dispatcher/batch-agent.yaml.md) |
| [kubernetes/ci-cd/dispatcher/publish.sh](../../srcs/kubernetes/ci-cd/dispatcher/publish.sh) | [입력과 참조](kubernetes/ci-cd/dispatcher/publish.sh.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_ci.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_ci.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_ci.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_model_compatibility.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_model_compatibility.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_model_compatibility.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_stream_release.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_stream_release.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_stream_release.py.md) |
