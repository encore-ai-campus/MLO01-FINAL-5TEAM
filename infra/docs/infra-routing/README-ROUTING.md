# 인프라 소스 파일별 안내

설치 순서는 [배포와 운영](../../README.md#배포와-운영)에서 확인합니다. 아래 표는 변경할 매니페스트나 플레이북을 찾을 때 사용합니다.

| 구성 | 소스·설정 파일 | 라우팅 문서 |
|---|---|---|
| 워커 내장 코드 검사 | [worker-image.sh](../../srcs/kubernetes/ci-cd/dispatcher/worker-image.sh) | [입력과 동작](kubernetes/ci-cd/dispatcher/worker-image.sh.md) |
| 워커 최초 교체 후보 검토 | [worker_review.py](../../srcs/kubernetes/ci-cd/dispatcher/worker_review.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/worker_review.py.md) |
| 워커 최초 교체 회귀 검사 | [test_worker_handover.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_worker_handover.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_worker_handover.py.md) |
| MLflow 최초 인수와 복구 기준 검사 | [mlflow_handover.py](../../srcs/kubernetes/ci-cd/argocd/mlflow_handover.py) | [입력과 동작](kubernetes/ci-cd/argocd/mlflow_handover.py.md) |
| AWS 환경별 Terraform | [infra.sh](../../srcs/terraform/infra.sh) | [모드와 연결 경로](terraform/README.md) |
| GitOps main 이미지 갱신 | [gitops_main.py](../../srcs/kubernetes/ci-cd/argocd/gitops_main.py) | [입력과 동작](kubernetes/ci-cd/argocd/gitops_main.py.md) |
| Jenkins 잠금 조회 회귀 검사 | [test_lock_reads.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_lock_reads.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_lock_reads.py.md) |
| 중지된 Job 배포 판단 회귀 검사 | [test_job_guard.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_job_guard.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_job_guard.py.md) |
| Redis 최초 인수 회귀 검사 | [test_redis_handover.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_redis_handover.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_redis_handover.py.md) |
| MLflow 동기화·복구 회귀 검사 | [test_mlflow_handover.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_mlflow_handover.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_mlflow_handover.py.md) |
| GitOps main 이미지 갱신 | [test_gitops_main.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_gitops_main.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_gitops_main.py.md) |
| GitOps main 전환 | [gitops-main.yaml](../../srcs/kubernetes/ci-cd/argocd/gitops-main.yaml) | [입력과 동작](kubernetes/ci-cd/argocd/gitops-main.yaml.md) |
| GitOps 저장소 연결과 앱별 전환 | [gitops_cutover.py](../../srcs/kubernetes/ci-cd/argocd/gitops_cutover.py) | [입력과 동작](kubernetes/ci-cd/argocd/gitops_cutover.py.md) |
| 복구 기준과 서비스 전환 준비 | [cutover_review.py](../../srcs/kubernetes/ci-cd/argocd/cutover_review.py) | [입력과 동작](kubernetes/ci-cd/argocd/cutover_review.py.md) |
| 외부 실행 코드와 개발 소스 대조 | [runtime_code.py](../../srcs/kubernetes/ci-cd/argocd/runtime_code.py) | [입력과 동작](kubernetes/ci-cd/argocd/runtime_code.py.md) |
| 외부 실행 코드 검사 회귀 테스트 | [test_runtime_code.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_runtime_code.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_runtime_code.py.md) |
| GitOps 전환 검사 | [test_gitops_cutover.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_gitops_cutover.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_gitops_cutover.py.md) |
| 전환 준비 회귀 검사 | [test_cutover_review.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_cutover_review.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_cutover_review.py.md) |
| GitOps 배포 변경안 | [gitops.py](../../srcs/kubernetes/ci-cd/argocd/gitops.py) | [입력과 동작](kubernetes/ci-cd/argocd/gitops.py.md) |
| GitOps 변경안 회귀 검사 | [test_gitops.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_gitops.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_gitops.py.md) |
| 중지된 SparkApplication 이미지 준비 | [operator_cd.py](../../srcs/kubernetes/ci-cd/argocd/operator_cd.py) | [입력과 동작](kubernetes/ci-cd/argocd/operator_cd.py.md) |
| SparkApplication 배포 회귀 검사 | [test_operator_cd.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_operator_cd.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_operator_cd.py.md) |
| SparkApplication 공통 리소스 | [Kustomization](../../srcs/kubernetes/spark-operator/streaming/Kustomization) | [입력과 동작](kubernetes/spark-operator/streaming/Kustomization.md) |
| 서비스별 성공 버전 저장 | [success.py](../../srcs/kubernetes/ci-cd/dispatcher/success.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/success.py.md) |
| 서비스별 성공 이력 회귀 검사 | [test_success.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_success.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_success.py.md) |
| CD 최초 기록 보호 회귀 검사 | [test_cd_baseline.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_cd_baseline.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_cd_baseline.py.md) |
| Jenkins CD 영속 기록 에이전트 | [cd-agent.yaml](../../srcs/kubernetes/ci-cd/dispatcher/cd-agent.yaml) | [입력과 동작](kubernetes/ci-cd/dispatcher/cd-agent.yaml.md) |
| CI·CD 성공 기록 전용 볼륨 | [success-volumes.yaml](../../srcs/kubernetes/ci-cd/dispatcher/success-volumes.yaml) | [입력과 동작](kubernetes/ci-cd/dispatcher/success-volumes.yaml.md) |
| CI 성공 기록 에이전트 | [ci-success-agent.yaml](../../srcs/kubernetes/ci-cd/dispatcher/ci-success-agent.yaml) | [CI 마운트](kubernetes/ci-cd/dispatcher/ci-success-agent.yaml.md) |
| 서비스별 복구 버전 선택 | [recovery.py](../../srcs/kubernetes/ci-cd/dispatcher/recovery.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/recovery.py.md) |
| 성공 버전 선택 회귀 검사 | [test_recovery.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_recovery.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_recovery.py.md) |
| 수동 재빌드 잡 | [Jenkinsfile](../../srcs/kubernetes/ci-cd/dispatcher/rebuild/Jenkinsfile) | [입력과 동작](kubernetes/ci-cd/dispatcher/rebuild/Jenkinsfile.md) |
| 재빌드 기록 조회 파드 | [agent.yaml](../../srcs/kubernetes/ci-cd/dispatcher/rebuild/agent.yaml) | [입력과 동작](kubernetes/ci-cd/dispatcher/rebuild/agent.yaml.md) |
| Discord 배포 승인 | [discord_approval.py](../../srcs/kubernetes/ci-cd/argocd/discord_approval.py) | [입력과 동작](kubernetes/ci-cd/argocd/discord_approval.py.md) |
| GitOps 설정 검토 회귀 검사 | [test_config_review.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_config_review.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_config_review.py.md) |
| GitOps 설정 검토 잡 | [Jenkinsfile](../../srcs/kubernetes/ci-cd/argocd/config-review/Jenkinsfile) | [입력과 동작](kubernetes/ci-cd/argocd/config-review/Jenkinsfile.md) |
| GitOps 설정 검증 | [config_review.py](../../srcs/kubernetes/ci-cd/argocd/config_review.py) | [입력과 동작](kubernetes/ci-cd/argocd/config_review.py.md) |
| 외부 참조 회귀 검사 | [test_external_refs.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_external_refs.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_external_refs.py.md) |
| Jenkins SSH 잠금 조회 | [lock_reads.py](../../srcs/kubernetes/ci-cd/argocd/lock_reads.py) | [입력과 동작](kubernetes/ci-cd/argocd/lock_reads.py.md) |
| 배포 SSH 제한기 검토 사본 생성 | [prepare_lock_reads.py](../../srcs/kubernetes/ci-cd/argocd/prepare_lock_reads.py) | [입력과 동작](kubernetes/ci-cd/argocd/prepare_lock_reads.py.md) |
| 중지된 Job의 재개 차단 확인 | [job_guard.py](../../srcs/kubernetes/ci-cd/argocd/job_guard.py) | [입력과 동작](kubernetes/ci-cd/argocd/job_guard.py.md) |
| Redis 최초 인수와 파일 대조 | [redis_handover.py](../../srcs/kubernetes/ci-cd/argocd/redis_handover.py) | [입력과 동작](kubernetes/ci-cd/argocd/redis_handover.py.md) |
| Redis 이미지 전환 비교 | [redis_transition.py](../../srcs/kubernetes/ci-cd/argocd/redis_transition.py) | [입력과 동작](kubernetes/ci-cd/argocd/redis_transition.py.md) |
| ConfigMap 복구 전용 SSH 명령 제한 | [recovery_ssh.py](../../srcs/kubernetes/ci-cd/argocd/recovery_ssh.py) | [입력과 동작](kubernetes/ci-cd/argocd/recovery_ssh.py.md) |
| 복구 SSH와 권한 회귀 검사 | [test_recovery_ssh.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_recovery_ssh.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_recovery_ssh.py.md) |
| ConfigMap 복구 전용 접근 권한 | [recovery-access.yaml](../../srcs/kubernetes/ci-cd/argocd/recovery-access.yaml) | [입력과 동작](kubernetes/ci-cd/argocd/recovery-access.yaml.md) |
| 배포 이력 기반 ConfigMap 자동 복구 | [configmap_recovery.py](../../srcs/kubernetes/ci-cd/argocd/configmap_recovery.py) | [입력과 동작](kubernetes/ci-cd/argocd/configmap_recovery.py.md) |
| ConfigMap 자동 복구 회귀 검사 | [test_configmap_recovery.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_configmap_recovery.py) | [입력과 동작](kubernetes/ci-cd/dispatcher/tests/test_configmap_recovery.py.md) |
| ConfigMap 보존 및 복구 검사 | [configmap_guard.py](../../srcs/kubernetes/ci-cd/argocd/configmap_guard.py) | [입력과 동작](kubernetes/ci-cd/argocd/configmap_guard.py.md) |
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
| 배포 중 작업 생성·재개 제한 | [release-lock.yaml](../../srcs/kubernetes/ci-cd/argocd/release-lock.yaml) | [입력과 동작](kubernetes/ci-cd/argocd/release-lock.yaml.md) |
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
| CD 최초 이미지 기준 확인 | [baseline.py](../../srcs/kubernetes/ci-cd/argocd/baseline.py) | [입력과 동작](kubernetes/ci-cd/argocd/baseline.py.md) |
| 파드 응답 검사 | [service_probe.py](../../srcs/kubernetes/ci-cd/argocd/service_probe.py) | [입력과 동작](kubernetes/ci-cd/argocd/service_probe.py.md) |
| 재생 Job 생성 | [start.py](../../srcs/kubernetes/replay/start.py) | [입력과 동작](kubernetes/replay/start.py.md) |
| Airflow 재생 권한 | [airflow_replay.py](../../srcs/support/rustfs/airflow_replay.py) | [정책 생성과 시작 전 검사](support/rustfs/airflow_replay.py.md) |
| 신규 재생 권한 추가 | [replay_grants.py](../../srcs/support/rustfs/replay_grants.py) | [계정별 권한 추가와 확인](support/rustfs/replay_grants.py.md) |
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
| Cloudflare 설정 보존 | [kustomization.yaml](../../srcs/kubernetes/cloudflared/kustomization.yaml) | [입력과 동작](kubernetes/cloudflared/kustomization.yaml.md) |
| 쇼핑몰 시연용 Quick Tunnel | [deployment.yaml](../../srcs/kubernetes/cloudflared/deployment.yaml) | [연결 대상과 임시 주소](kubernetes/cloudflared/deployment.yaml.md) |
| 쇼핑몰 프론트 Service | [service.yaml](../../srcs/kubernetes/frontend/service.yaml) | [파드 선택 라벨과 포트](kubernetes/frontend/service.yaml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/tasks/dispatch.yml](../../srcs/ansible/roles/hybrid_link/tasks/dispatch.yml) | [dispatch.yml 안내](ansible/roles/hybrid_link/tasks/dispatch.yml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/templates/dispatch-client.conf.j2](../../srcs/ansible/roles/hybrid_link/templates/dispatch-client.conf.j2) | [dispatch-client.conf.j2 안내](ansible/roles/hybrid_link/templates/dispatch-client.conf.j2.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/templates/dispatch-sshd.conf.j2](../../srcs/ansible/roles/hybrid_link/templates/dispatch-sshd.conf.j2) | [dispatch-sshd.conf.j2 안내](ansible/roles/hybrid_link/templates/dispatch-sshd.conf.j2.md) |
| 하이브리드 #432 | [ansible/roles/aws_node_exporter/tasks/main.yml](../../srcs/ansible/roles/aws_node_exporter/tasks/main.yml) | [main.yml 안내](ansible/roles/aws_node_exporter/tasks/main.yml.md) |
| 하이브리드 #432 | [ansible/roles/aws_prometheus/tasks/main.yml](../../srcs/ansible/roles/aws_prometheus/tasks/main.yml) | [main.yml 안내](ansible/roles/aws_prometheus/tasks/main.yml.md) |
| 하이브리드 #432 | [ansible/roles/aws_prometheus/tasks/reload.yml](../../srcs/ansible/roles/aws_prometheus/tasks/reload.yml) | [reload.yml 안내](ansible/roles/aws_prometheus/tasks/reload.yml.md) |
| 하이브리드 #432 | [ansible/roles/aws_prometheus/tasks/verify.yml](../../srcs/ansible/roles/aws_prometheus/tasks/verify.yml) | [verify.yml 안내](ansible/roles/aws_prometheus/tasks/verify.yml.md) |
| 하이브리드 #432 | [ansible/roles/aws_prometheus/templates/aws-vm.yml.j2](../../srcs/ansible/roles/aws_prometheus/templates/aws-vm.yml.j2) | [aws-vm.yml.j2 안내](ansible/roles/aws_prometheus/templates/aws-vm.yml.j2.md) |
| 하이브리드 #432 | [ansible/roles/aws_prometheus/vars/main.yml](../../srcs/ansible/roles/aws_prometheus/vars/main.yml) | [main.yml 안내](ansible/roles/aws_prometheus/vars/main.yml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/metrics.py](../../srcs/ansible/roles/hybrid_link/files/metrics.py) | [metrics.py 안내](ansible/roles/hybrid_link/files/metrics.py.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/test_metrics.py](../../srcs/ansible/roles/hybrid_link/files/test_metrics.py) | [test_metrics.py 안내](ansible/roles/hybrid_link/files/test_metrics.py.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/tasks/monitoring.yml](../../srcs/ansible/roles/hybrid_link/tasks/monitoring.yml) | [monitoring.yml 안내](ansible/roles/hybrid_link/tasks/monitoring.yml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/templates/hybrid-training-metrics.service.j2](../../srcs/ansible/roles/hybrid_link/templates/hybrid-training-metrics.service.j2) | [hybrid-training-metrics.service.j2 안내](ansible/roles/hybrid_link/templates/hybrid-training-metrics.service.j2.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/airflow_local_settings.py](../../srcs/ansible/roles/hybrid_link/files/airflow/airflow_local_settings.py) | [airflow_local_settings.py 안내](ansible/roles/hybrid_link/files/airflow/airflow_local_settings.py.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/dispatch.py](../../srcs/ansible/roles/hybrid_link/files/airflow/dispatch.py) | [dispatch.py 안내](ansible/roles/hybrid_link/files/airflow/dispatch.py.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/execute.py](../../srcs/ansible/roles/hybrid_link/files/airflow/execute.py) | [execute.py 안내](ansible/roles/hybrid_link/files/airflow/execute.py.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/inputs.py](../../srcs/ansible/roles/hybrid_link/files/airflow/inputs.py) | [inputs.py 안내](ansible/roles/hybrid_link/files/airflow/inputs.py.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/kustomization.yaml](../../srcs/ansible/roles/hybrid_link/files/airflow/kustomization.yaml) | [kustomization.yaml 안내](ansible/roles/hybrid_link/files/airflow/kustomization.yaml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/render.py](../../srcs/ansible/roles/hybrid_link/files/airflow/render.py) | [render.py 안내](ansible/roles/hybrid_link/files/airflow/render.py.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/routing.py](../../srcs/ansible/roles/hybrid_link/files/airflow/routing.py) | [routing.py 안내](ansible/roles/hybrid_link/files/airflow/routing.py.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/test_hybrid.py](../../srcs/ansible/roles/hybrid_link/files/airflow/test_hybrid.py) | [test_hybrid.py 안내](ansible/roles/hybrid_link/files/airflow/test_hybrid.py.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/transfer.py](../../srcs/ansible/roles/hybrid_link/files/airflow/transfer.py) | [transfer.py 안내](ansible/roles/hybrid_link/files/airflow/transfer.py.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/trial-279.yaml](../../srcs/ansible/roles/hybrid_link/files/airflow/trial-279.yaml) | [trial-279.yaml 안내](ansible/roles/hybrid_link/files/airflow/trial-279.yaml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/files/airflow/verify_pods.py](../../srcs/ansible/roles/hybrid_link/files/airflow/verify_pods.py) | [verify_pods.py 안내](ansible/roles/hybrid_link/files/airflow/verify_pods.py.md) |
| 하이브리드 #432 | [ansible/playbooks/hybrid-inventory.yml](../../srcs/ansible/playbooks/hybrid-inventory.yml) | [hybrid-inventory.yml 안내](ansible/playbooks/hybrid-inventory.yml.md) |
| 하이브리드 #432 | [ansible/playbooks/hybrid-link.yml](../../srcs/ansible/playbooks/hybrid-link.yml) | [hybrid-link.yml 안내](ansible/playbooks/hybrid-link.yml.md) |
| 하이브리드 #432 | [ansible/playbooks/hybrid.yml](../../srcs/ansible/playbooks/hybrid.yml) | [hybrid.yml 안내](ansible/playbooks/hybrid.yml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/tasks/client.yml](../../srcs/ansible/roles/hybrid_link/tasks/client.yml) | [client.yml 안내](ansible/roles/hybrid_link/tasks/client.yml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/tasks/identity.yml](../../srcs/ansible/roles/hybrid_link/tasks/identity.yml) | [identity.yml 안내](ansible/roles/hybrid_link/tasks/identity.yml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/tasks/server.yml](../../srcs/ansible/roles/hybrid_link/tasks/server.yml) | [server.yml 안내](ansible/roles/hybrid_link/tasks/server.yml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/tasks/verify.yml](../../srcs/ansible/roles/hybrid_link/tasks/verify.yml) | [verify.yml 안내](ansible/roles/hybrid_link/tasks/verify.yml.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/templates/client.conf.j2](../../srcs/ansible/roles/hybrid_link/templates/client.conf.j2) | [client.conf.j2 안내](ansible/roles/hybrid_link/templates/client.conf.j2.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/templates/forwarding.conf.j2](../../srcs/ansible/roles/hybrid_link/templates/forwarding.conf.j2) | [forwarding.conf.j2 안내](ansible/roles/hybrid_link/templates/forwarding.conf.j2.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_link/templates/hybrid-training-tunnel.service.j2](../../srcs/ansible/roles/hybrid_link/templates/hybrid-training-tunnel.service.j2) | [hybrid-training-tunnel.service.j2 안내](ansible/roles/hybrid_link/templates/hybrid-training-tunnel.service.j2.md) |
| 하이브리드 #432 | [ansible/roles/hybrid_training/tasks/main.yml](../../srcs/ansible/roles/hybrid_training/tasks/main.yml) | [main.yml 안내](ansible/roles/hybrid_training/tasks/main.yml.md) |
| AWS #432 | [cloud-frontend.yml](../../srcs/ansible/playbooks/cloud-frontend.yml) | [cloud-frontend.yml 안내](ansible/playbooks/cloud-frontend.yml.md) |
| AWS #432 | [cloud-inventory.yml](../../srcs/ansible/playbooks/cloud-inventory.yml) | [cloud-inventory.yml 안내](ansible/playbooks/cloud-inventory.yml.md) |
| AWS #432 | [ansible/playbooks/cloud-app-config.yml](../../srcs/ansible/playbooks/cloud-app-config.yml) | [cloud-app-config.yml 안내](ansible/playbooks/cloud-app-config.yml.md) |
| AWS #432 | [ansible/roles/cloud_secrets/tasks/main.yml](../../srcs/ansible/roles/cloud_secrets/tasks/main.yml) | [main.yml 안내](ansible/roles/cloud_secrets/tasks/main.yml.md) |
| AWS #432 | [ansible/roles/cloud_secrets/vars/main.yml](../../srcs/ansible/roles/cloud_secrets/vars/main.yml) | [main.yml 안내](ansible/roles/cloud_secrets/vars/main.yml.md) |
| AWS #432 | [ansible/roles/cloud_secrets/files/cloud_app_config.py](../../srcs/ansible/roles/cloud_secrets/files/cloud_app_config.py) | [cloud_app_config.py 안내](ansible/roles/cloud_secrets/files/cloud_app_config.py.md) |
| AWS #432 | [ansible/roles/cloud_secrets/files/test_cloud_app_config.py](../../srcs/ansible/roles/cloud_secrets/files/test_cloud_app_config.py) | [test_cloud_app_config.py 안내](ansible/roles/cloud_secrets/files/test_cloud_app_config.py.md) |
| AWS #432 | [ansible/playbooks/cloud-postgresql-apps.yml](../../srcs/ansible/playbooks/cloud-postgresql-apps.yml) | [cloud-postgresql-apps.yml 안내](ansible/playbooks/cloud-postgresql-apps.yml.md) |
| AWS #432 | [ansible/roles/cloud_postgresql_apps/files/bootstrap.py](../../srcs/ansible/roles/cloud_postgresql_apps/files/bootstrap.py) | [bootstrap.py 안내](ansible/roles/cloud_postgresql_apps/files/bootstrap.py.md) |
| AWS #432 | [ansible/roles/cloud_postgresql_apps/tasks/main.yml](../../srcs/ansible/roles/cloud_postgresql_apps/tasks/main.yml) | [main.yml 안내](ansible/roles/cloud_postgresql_apps/tasks/main.yml.md) |
| AWS #432 | [ansible/roles/cloud_postgresql_apps/tasks/package.yml](../../srcs/ansible/roles/cloud_postgresql_apps/tasks/package.yml) | [package.yml 안내](ansible/roles/cloud_postgresql_apps/tasks/package.yml.md) |
| AWS #432 | [ansible/roles/cloud_postgresql_apps/vars/main.yml](../../srcs/ansible/roles/cloud_postgresql_apps/vars/main.yml) | [main.yml 안내](ansible/roles/cloud_postgresql_apps/vars/main.yml.md) |
| AWS #432 | [ansible/playbooks/cloud-kafka-topics.yml](../../srcs/ansible/playbooks/cloud-kafka-topics.yml) | [cloud-kafka-topics.yml 안내](ansible/playbooks/cloud-kafka-topics.yml.md) |
| AWS #432 | [ansible/roles/cloud_kafka_topics/files/test_topics.py](../../srcs/ansible/roles/cloud_kafka_topics/files/test_topics.py) | [test_topics.py 안내](ansible/roles/cloud_kafka_topics/files/test_topics.py.md) |
| AWS #432 | [ansible/roles/cloud_kafka_topics/files/topics.py](../../srcs/ansible/roles/cloud_kafka_topics/files/topics.py) | [topics.py 안내](ansible/roles/cloud_kafka_topics/files/topics.py.md) |
| AWS #432 | [ansible/roles/cloud_kafka_topics/tasks/main.yml](../../srcs/ansible/roles/cloud_kafka_topics/tasks/main.yml) | [main.yml 안내](ansible/roles/cloud_kafka_topics/tasks/main.yml.md) |
| AWS #432 | [ansible/playbooks/cloud-pg-failback.yml](../../srcs/ansible/playbooks/cloud-pg-failback.yml) | [cloud-pg-failback.yml 안내](ansible/playbooks/cloud-pg-failback.yml.md) |
| AWS #432 | [ansible/roles/cloud_pg_failback/files/failback.py](../../srcs/ansible/roles/cloud_pg_failback/files/failback.py) | [failback.py 안내](ansible/roles/cloud_pg_failback/files/failback.py.md) |
| AWS #432 | [ansible/roles/cloud_pg_failback/files/team5-pg-failback.service](../../srcs/ansible/roles/cloud_pg_failback/files/team5-pg-failback.service) | [team5-pg-failback.service 안내](ansible/roles/cloud_pg_failback/files/team5-pg-failback.service.md) |
| AWS #432 | [ansible/roles/cloud_pg_failback/files/team5-pg-failback.timer](../../srcs/ansible/roles/cloud_pg_failback/files/team5-pg-failback.timer) | [team5-pg-failback.timer 안내](ansible/roles/cloud_pg_failback/files/team5-pg-failback.timer.md) |
| AWS #432 | [ansible/roles/cloud_pg_failback/files/test_failback.py](../../srcs/ansible/roles/cloud_pg_failback/files/test_failback.py) | [test_failback.py 안내](ansible/roles/cloud_pg_failback/files/test_failback.py.md) |
| AWS #432 | [ansible/roles/cloud_pg_failback/tasks/main.yml](../../srcs/ansible/roles/cloud_pg_failback/tasks/main.yml) | [main.yml 안내](ansible/roles/cloud_pg_failback/tasks/main.yml.md) |
| AWS #432 | [ansible/playbooks/cloud-postgresql-backup.yml](../../srcs/ansible/playbooks/cloud-postgresql-backup.yml) | [cloud-postgresql-backup.yml 안내](ansible/playbooks/cloud-postgresql-backup.yml.md) |
| AWS #432 | [ansible/playbooks/cloud-postgresql-restore.yml](../../srcs/ansible/playbooks/cloud-postgresql-restore.yml) | [cloud-postgresql-restore.yml 안내](ansible/playbooks/cloud-postgresql-restore.yml.md) |
| AWS #432 | [ansible/playbooks/cloud-postgresql-verify.yml](../../srcs/ansible/playbooks/cloud-postgresql-verify.yml) | [cloud-postgresql-verify.yml 안내](ansible/playbooks/cloud-postgresql-verify.yml.md) |
| AWS #432 | [ansible/roles/cloud_postgresql_restore/files/drill.py](../../srcs/ansible/roles/cloud_postgresql_restore/files/drill.py) | [drill.py 안내](ansible/roles/cloud_postgresql_restore/files/drill.py.md) |
| AWS #432 | [ansible/roles/cloud_postgresql_restore/files/test_drill.py](../../srcs/ansible/roles/cloud_postgresql_restore/files/test_drill.py) | [test_drill.py 안내](ansible/roles/cloud_postgresql_restore/files/test_drill.py.md) |
| AWS #432 | [ansible/roles/cloud_postgresql_restore/tasks/main.yml](../../srcs/ansible/roles/cloud_postgresql_restore/tasks/main.yml) | [main.yml 안내](ansible/roles/cloud_postgresql_restore/tasks/main.yml.md) |
| AWS #432 | [ansible/roles/postgresql_backup/files/team5-pg-backup-aws.service](../../srcs/ansible/roles/postgresql_backup/files/team5-pg-backup-aws.service) | [team5-pg-backup-aws.service 안내](ansible/roles/postgresql_backup/files/team5-pg-backup-aws.service.md) |
| AWS #432 | [ansible/roles/postgresql_backup/tasks/cloud-contract.yml](../../srcs/ansible/roles/postgresql_backup/tasks/cloud-contract.yml) | [cloud-contract.yml 안내](ansible/roles/postgresql_backup/tasks/cloud-contract.yml.md) |
| AWS #432 | [ansible/roles/postgresql_backup/tasks/cloud-health.yml](../../srcs/ansible/roles/postgresql_backup/tasks/cloud-health.yml) | [cloud-health.yml 안내](ansible/roles/postgresql_backup/tasks/cloud-health.yml.md) |
| AWS #432 | [ansible/roles/postgresql_backup/tasks/cloud-repository.yml](../../srcs/ansible/roles/postgresql_backup/tasks/cloud-repository.yml) | [cloud-repository.yml 안내](ansible/roles/postgresql_backup/tasks/cloud-repository.yml.md) |
| AWS #432 | [ansible/playbooks/cloud-monitoring.yml](../../srcs/ansible/playbooks/cloud-monitoring.yml) | [cloud-monitoring.yml 안내](ansible/playbooks/cloud-monitoring.yml.md) |
| AWS #432 | [ansible/roles/cloud_monitoring/files/render.py](../../srcs/ansible/roles/cloud_monitoring/files/render.py) | [render.py 안내](ansible/roles/cloud_monitoring/files/render.py.md) |
| AWS #432 | [ansible/roles/cloud_monitoring/files/test_render.py](../../srcs/ansible/roles/cloud_monitoring/files/test_render.py) | [test_render.py 안내](ansible/roles/cloud_monitoring/files/test_render.py.md) |
| AWS #432 | [ansible/roles/cloud_monitoring/tasks/deploy.yml](../../srcs/ansible/roles/cloud_monitoring/tasks/deploy.yml) | [deploy.yml 안내](ansible/roles/cloud_monitoring/tasks/deploy.yml.md) |
| AWS #432 | [ansible/roles/cloud_monitoring/tasks/preflight.yml](../../srcs/ansible/roles/cloud_monitoring/tasks/preflight.yml) | [preflight.yml 안내](ansible/roles/cloud_monitoring/tasks/preflight.yml.md) |
| AWS #432 | [ansible/roles/cloud_monitoring/tasks/render.yml](../../srcs/ansible/roles/cloud_monitoring/tasks/render.yml) | [render.yml 안내](ansible/roles/cloud_monitoring/tasks/render.yml.md) |
| AWS #432 | [ansible/roles/cloud_monitoring/tasks/verify.yml](../../srcs/ansible/roles/cloud_monitoring/tasks/verify.yml) | [verify.yml 안내](ansible/roles/cloud_monitoring/tasks/verify.yml.md) |
| AWS #432 | [ansible/roles/cloud_monitoring/vars/main.yml](../../srcs/ansible/roles/cloud_monitoring/vars/main.yml) | [main.yml 안내](ansible/roles/cloud_monitoring/vars/main.yml.md) |
| AWS #432 | [cloud.yml](../../srcs/ansible/playbooks/cloud.yml) | [cloud.yml 안내](ansible/playbooks/cloud.yml.md) |
| AWS #432 | [deployment.yaml](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/deployment.yaml) | [deployment.yaml 안내](ansible/roles/cloud_frontend/files/frontend-envoy/deployment.yaml.md) |
| AWS #432 | [envoy.yaml](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/envoy.yaml) | [envoy.yaml 안내](ansible/roles/cloud_frontend/files/frontend-envoy/envoy.yaml.md) |
| AWS #432 | [kustomization.yaml](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/kustomization.yaml) | [kustomization.yaml 안내](ansible/roles/cloud_frontend/files/frontend-envoy/kustomization.yaml.md) |
| AWS #432 | [test_proxy.py](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/test_proxy.py) | [test_proxy.py 안내](ansible/roles/cloud_frontend/files/frontend-envoy/test_proxy.py.md) |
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
| 실시간 웹 행동 판정 | [decision.yaml](../../srcs/kubernetes/live-spark-decision/decision.yaml) · [kustomization.yaml](../../srcs/kubernetes/live-spark-decision/kustomization.yaml) | [실시간 판정기와 전용 자원](kubernetes/live-spark-decision/decision.yaml.md) · [렌더링 범위](kubernetes/live-spark-decision/kustomization.yaml.md) |
| 재생용 Spark 공통 자원 | [resources.yaml](../../srcs/kubernetes/spark/resources.yaml) | [드라이버·실행기 요청량](kubernetes/spark/resources.yaml.md) |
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
| Airflow 공통 학습·성능 하락 진입 | [common_model_retraining.py](../../srcs/kubernetes/airflow/dags/common_model_retraining.py) | [공통 감사와 트리거](kubernetes/airflow/dags/common_model_retraining.py.md) |
| Airflow 서버 이미지 빌드 | [Dockerfile.control](../../srcs/kubernetes/airflow/Dockerfile.control) | [정책 포함 및 빌드 검사](kubernetes/airflow/Dockerfile.control.md) |
| Airflow 이미지 DAG 검사 | [check_dags.py](../../srcs/kubernetes/ci-cd/dispatcher/check_dags.py) | [네트워크 없는 이미지 검사](kubernetes/ci-cd/dispatcher/check_dags.py.md) |
| Airflow 학습 이미지 릴리스 | [worker-release.yaml](../../srcs/kubernetes/airflow/worker-release.yaml) | [이미지 digest와 소스 커밋](kubernetes/airflow/worker-release.yaml.md) |
| Airflow 이미지 | [Dockerfile](../../srcs/kubernetes/airflow/Dockerfile) | [KubernetesExecutor 공급자](kubernetes/airflow/Dockerfile.md) |
| MLflow 추적 서버 | [components.yaml](../../srcs/kubernetes/mlflow/components.yaml) | [내부 Service·PostgreSQL·RustFS 연결](kubernetes/mlflow/components.yaml.md) |
| Delta 테이블 분류 | [table-paths.patch](../../srcs/kubernetes/delta/table-paths.patch) | [테이블별 저장 위치 선택](kubernetes/delta/table-paths.patch.md) |
| RustFS Delta 권한 | [delta-layer-access.json](../../srcs/support/rustfs/delta-layer-access.json) | [Bronze·Gold 접두 경로](support/rustfs/delta-layer-access.json.md) |
| 추천 API 실행별 읽기 | [서빙 정책](../../srcs/support/rustfs/rec-model-serving-policy.json) · [생성기](../../srcs/support/rustfs/fallback_read_policy.py) | [실행·판본별 권한 검토](../support/rustfs/README.md#추천-api의-실행별-대체-인기-목록) |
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
| [ansible/playbooks/kafka-clean-retention.yml](../../srcs/ansible/playbooks/kafka-clean-retention.yml) | [정제 토픽 30일 보존](ansible/playbooks/kafka-clean-retention.yml.md) |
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

## ansible/inventories

| 소스·설정 | 라우팅 문서 |
|---|---|
| [ansible/inventories/onprem/backup-vars.example.yml](../../srcs/ansible/inventories/onprem/backup-vars.example.yml) | [입력과 참조](ansible/inventories/onprem/backup-vars.example.yml.md) |

## ansible/playbooks

| 소스·설정 | 라우팅 문서 |
|---|---|
| [ansible/playbooks/kafka-replay-topics.yml](../../srcs/ansible/playbooks/kafka-replay-topics.yml) | [입력과 참조](ansible/playbooks/kafka-replay-topics.yml.md) |

## ansible/roles

| 소스·설정 | 라우팅 문서 |
|---|---|
| [ansible/roles/postgresql_backup/files/team5-pg-backup.service](../../srcs/ansible/roles/postgresql_backup/files/team5-pg-backup.service) | [입력과 참조](ansible/roles/postgresql_backup/files/team5-pg-backup.service.md) |
| [ansible/roles/postgresql_backup/files/team5-pg-backup.timer](../../srcs/ansible/roles/postgresql_backup/files/team5-pg-backup.timer) | [입력과 참조](ansible/roles/postgresql_backup/files/team5-pg-backup.timer.md) |
| [ansible/roles/postgresql_backup/tasks/activate.yml](../../srcs/ansible/roles/postgresql_backup/tasks/activate.yml) | [입력과 참조](ansible/roles/postgresql_backup/tasks/activate.yml.md) |
| [ansible/roles/postgresql_backup/tasks/main.yml](../../srcs/ansible/roles/postgresql_backup/tasks/main.yml) | [입력과 참조](ansible/roles/postgresql_backup/tasks/main.yml.md) |
| [ansible/roles/postgresql_backup/templates/pgbackrest.conf.j2](../../srcs/ansible/roles/postgresql_backup/templates/pgbackrest.conf.j2) | [입력과 참조](ansible/roles/postgresql_backup/templates/pgbackrest.conf.j2.md) |
| [ansible/roles/postgresql_backup/templates/run-backup.sh.j2](../../srcs/ansible/roles/postgresql_backup/templates/run-backup.sh.j2) | [입력과 참조](ansible/roles/postgresql_backup/templates/run-backup.sh.j2.md) |

## kubernetes/airflow

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/airflow/dags/common_model_retraining.py](../../srcs/kubernetes/airflow/dags/common_model_retraining.py) | [입력과 참조](kubernetes/airflow/dags/common_model_retraining.py.md) |
| [kubernetes/airflow/dags/replay_automation.py](../../srcs/kubernetes/airflow/dags/replay_automation.py) | [입력과 참조](kubernetes/airflow/dags/replay_automation.py.md) |
| [kubernetes/airflow/dags/rustfs_d_backup_daily.py](../../srcs/kubernetes/airflow/dags/rustfs_d_backup_daily.py) | [입력과 참조](kubernetes/airflow/dags/rustfs_d_backup_daily.py.md) |
| [kubernetes/airflow/Dockerfile.control](../../srcs/kubernetes/airflow/Dockerfile.control) | [입력과 참조](kubernetes/airflow/Dockerfile.control.md) |
| [kubernetes/airflow/Dockerfile.control.dockerignore](../../srcs/kubernetes/airflow/Dockerfile.control.dockerignore) | [입력과 참조](kubernetes/airflow/Dockerfile.control.dockerignore.md) |
| [kubernetes/airflow/Dockerfile.task](../../srcs/kubernetes/airflow/Dockerfile.task) | [입력과 참조](kubernetes/airflow/Dockerfile.task.md) |
| [kubernetes/airflow/Dockerfile.task.dockerignore](../../srcs/kubernetes/airflow/Dockerfile.task.dockerignore) | [입력과 참조](kubernetes/airflow/Dockerfile.task.dockerignore.md) |
| [kubernetes/airflow/task/kustomization.yaml](../../srcs/kubernetes/airflow/task/kustomization.yaml) | [입력과 참조](kubernetes/airflow/task/kustomization.yaml.md) |
| [kubernetes/airflow/task/pod-template.yaml](../../srcs/kubernetes/airflow/task/pod-template.yaml) | [입력과 참조](kubernetes/airflow/task/pod-template.yaml.md) |

## kubernetes/backend

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/backend/kustomization.yaml](../../srcs/kubernetes/backend/kustomization.yaml) | [입력과 참조](kubernetes/backend/kustomization.yaml.md) |
| [kubernetes/backend/pdb.yaml](../../srcs/kubernetes/backend/pdb.yaml) | [입력과 참조](kubernetes/backend/pdb.yaml.md) |
| [kubernetes/backend/ranking-selection.yaml](../../srcs/kubernetes/backend/ranking-selection.yaml) | [입력과 참조](kubernetes/backend/ranking-selection.yaml.md) |

## kubernetes/cart-worker

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/cart-worker/kustomization.yaml](../../srcs/kubernetes/cart-worker/kustomization.yaml) | [입력과 참조](kubernetes/cart-worker/kustomization.yaml.md) |

## kubernetes/ci-cd

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/ci-cd/argocd/.gitattributes](../../srcs/kubernetes/ci-cd/argocd/.gitattributes) | [입력과 참조](kubernetes/ci-cd/argocd/.gitattributes.md) |
| [kubernetes/ci-cd/argocd/gitops-source-guard.yaml](../../srcs/kubernetes/ci-cd/argocd/gitops-source-guard.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/gitops-source-guard.yaml.md) |
| [kubernetes/ci-cd/argocd/airflow_policy.py](../../srcs/kubernetes/ci-cd/argocd/airflow_policy.py) | [입력과 참조](kubernetes/ci-cd/argocd/airflow_policy.py.md) |
| [kubernetes/ci-cd/argocd/web_policy.py](../../srcs/kubernetes/ci-cd/argocd/web_policy.py) | [입력과 참조](kubernetes/ci-cd/argocd/web_policy.py.md) |
| [kubernetes/ci-cd/argocd/airflow_release.py](../../srcs/kubernetes/ci-cd/argocd/airflow_release.py) | [입력과 참조](kubernetes/ci-cd/argocd/airflow_release.py.md) |
| [kubernetes/ci-cd/argocd/apps/airflow-task-release.yaml](../../srcs/kubernetes/ci-cd/argocd/apps/airflow-task-release.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/apps/airflow-task-release.yaml.md) |
| [kubernetes/ci-cd/argocd/apps/airflow.yaml](../../srcs/kubernetes/ci-cd/argocd/apps/airflow.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/apps/airflow.yaml.md) |
| [kubernetes/ci-cd/argocd/apps/backend.yaml](../../srcs/kubernetes/ci-cd/argocd/apps/backend.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/apps/backend.yaml.md) |
| [kubernetes/ci-cd/argocd/apps/cart-worker.yaml](../../srcs/kubernetes/ci-cd/argocd/apps/cart-worker.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/apps/cart-worker.yaml.md) |
| [kubernetes/ci-cd/argocd/apps/conversion-request-worker.yaml](../../srcs/kubernetes/ci-cd/argocd/apps/conversion-request-worker.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/apps/conversion-request-worker.yaml.md) |
| [kubernetes/ci-cd/argocd/apps/day-close.yaml](../../srcs/kubernetes/ci-cd/argocd/apps/day-close.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/apps/day-close.yaml.md) |
| [kubernetes/ci-cd/argocd/apps/frontend.yaml](../../srcs/kubernetes/ci-cd/argocd/apps/frontend.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/apps/frontend.yaml.md) |
| [kubernetes/ci-cd/argocd/apps/mlflow.yaml](../../srcs/kubernetes/ci-cd/argocd/apps/mlflow.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/apps/mlflow.yaml.md) |
| [kubernetes/ci-cd/argocd/apps/replay.yaml](../../srcs/kubernetes/ci-cd/argocd/apps/replay.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/apps/replay.yaml.md) |
| [kubernetes/ci-cd/argocd/image_release.py](../../srcs/kubernetes/ci-cd/argocd/image_release.py) | [입력과 참조](kubernetes/ci-cd/argocd/image_release.py.md) |
| [kubernetes/ci-cd/argocd/kustomization.yaml](../../srcs/kubernetes/ci-cd/argocd/kustomization.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/kustomization.yaml.md) |
| [kubernetes/ci-cd/argocd/namespace.yaml](../../srcs/kubernetes/ci-cd/argocd/namespace.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/namespace.yaml.md) |
| [kubernetes/ci-cd/argocd/pending/delta.yaml](../../srcs/kubernetes/ci-cd/argocd/pending/delta.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/pending/delta.yaml.md) |
| [kubernetes/ci-cd/argocd/pending/feedback-bronze-1216.yaml](../../srcs/kubernetes/ci-cd/argocd/pending/feedback-bronze-1216.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/pending/feedback-bronze-1216.yaml.md) |
| [kubernetes/ci-cd/argocd/pending/redis-consumer.yaml](../../srcs/kubernetes/ci-cd/argocd/pending/redis-consumer.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/pending/redis-consumer.yaml.md) |
| [kubernetes/ci-cd/argocd/pending/spark-nov-full.yaml](../../srcs/kubernetes/ci-cd/argocd/pending/spark-nov-full.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/pending/spark-nov-full.yaml.md) |
| [kubernetes/ci-cd/argocd/pending/spark.yaml](../../srcs/kubernetes/ci-cd/argocd/pending/spark.yaml) | [입력과 참조](kubernetes/ci-cd/argocd/pending/spark.yaml.md) |
| [kubernetes/ci-cd/argocd/release.py](../../srcs/kubernetes/ci-cd/argocd/release.py) | [입력과 참조](kubernetes/ci-cd/argocd/release.py.md) |
| [kubernetes/ci-cd/argocd/retraining_guard.py](../../srcs/kubernetes/ci-cd/argocd/retraining_guard.py) | [입력과 참조](kubernetes/ci-cd/argocd/retraining_guard.py.md) |
| [kubernetes/ci-cd/argocd/stream_guard.py](../../srcs/kubernetes/ci-cd/argocd/stream_guard.py) | [입력과 참조](kubernetes/ci-cd/argocd/stream_guard.py.md) |
| [kubernetes/ci-cd/argocd/stream_probe.py](../../srcs/kubernetes/ci-cd/argocd/stream_probe.py) | [입력과 참조](kubernetes/ci-cd/argocd/stream_probe.py.md) |
| [kubernetes/ci-cd/backend/api-agent.yaml](../../srcs/kubernetes/ci-cd/backend/api-agent.yaml) | [입력과 참조](kubernetes/ci-cd/backend/api-agent.yaml.md) |
| [kubernetes/ci-cd/backend/api-build-agent.yaml](../../srcs/kubernetes/ci-cd/backend/api-build-agent.yaml) | [입력과 참조](kubernetes/ci-cd/backend/api-build-agent.yaml.md) |
| [kubernetes/ci-cd/backend/build-and-check-image.sh](../../srcs/kubernetes/ci-cd/backend/build-and-check-image.sh) | [입력과 참조](kubernetes/ci-cd/backend/build-and-check-image.sh.md) |
| [kubernetes/ci-cd/backend/check-image-http.py](../../srcs/kubernetes/ci-cd/backend/check-image-http.py) | [입력과 참조](kubernetes/ci-cd/backend/check-image-http.py.md) |
| [kubernetes/ci-cd/backend/check-model-compatibility.sh](../../srcs/kubernetes/ci-cd/backend/check-model-compatibility.sh) | [입력과 참조](kubernetes/ci-cd/backend/check-model-compatibility.sh.md) |
| [kubernetes/ci-cd/backend/check-model-http.py](../../srcs/kubernetes/ci-cd/backend/check-model-http.py) | [입력과 참조](kubernetes/ci-cd/backend/check-model-http.py.md) |
| [kubernetes/ci-cd/backend/check-model-http.sh](../../srcs/kubernetes/ci-cd/backend/check-model-http.sh) | [입력과 참조](kubernetes/ci-cd/backend/check-model-http.sh.md) |
| [kubernetes/ci-cd/backend/Jenkinsfile](../../srcs/kubernetes/ci-cd/backend/Jenkinsfile) | [입력과 참조](kubernetes/ci-cd/backend/Jenkinsfile.md) |
| [kubernetes/ci-cd/backend/make_model_case.py](../../srcs/kubernetes/ci-cd/backend/make_model_case.py) | [입력과 참조](kubernetes/ci-cd/backend/make_model_case.py.md) |
| [kubernetes/ci-cd/backend/model-http.sql](../../srcs/kubernetes/ci-cd/backend/model-http.sql) | [입력과 참조](kubernetes/ci-cd/backend/model-http.sql.md) |
| [kubernetes/ci-cd/backend/run-api-tests.sh](../../srcs/kubernetes/ci-cd/backend/run-api-tests.sh) | [입력과 참조](kubernetes/ci-cd/backend/run-api-tests.sh.md) |
| [kubernetes/ci-cd/backend/run-tests.sh](../../srcs/kubernetes/ci-cd/backend/run-tests.sh) | [입력과 참조](kubernetes/ci-cd/backend/run-tests.sh.md) |
| [kubernetes/ci-cd/backend/verify_model_case.py](../../srcs/kubernetes/ci-cd/backend/verify_model_case.py) | [입력과 참조](kubernetes/ci-cd/backend/verify_model_case.py.md) |
| [kubernetes/ci-cd/build/.gitattributes](../../srcs/kubernetes/ci-cd/build/.gitattributes) | [입력과 참조](kubernetes/ci-cd/build/.gitattributes.md) |
| [kubernetes/ci-cd/build/build.sh](../../srcs/kubernetes/ci-cd/build/build.sh) | [입력과 참조](kubernetes/ci-cd/build/build.sh.md) |
| [kubernetes/ci-cd/build/build_selected.py](../../srcs/kubernetes/ci-cd/build/build_selected.py) | [입력과 참조](kubernetes/ci-cd/build/build_selected.py.md) |
| [kubernetes/ci-cd/build/docker-bake.hcl](../../srcs/kubernetes/ci-cd/build/docker-bake.hcl) | [입력과 참조](kubernetes/ci-cd/build/docker-bake.hcl.md) |
| [kubernetes/ci-cd/build/README.md](../../srcs/kubernetes/ci-cd/build/README.md) | [입력과 참조](kubernetes/ci-cd/build/README.md.md) |
| [kubernetes/ci-cd/build/tests/test_build.py](../../srcs/kubernetes/ci-cd/build/tests/test_build.py) | [입력과 참조](kubernetes/ci-cd/build/tests/test_build.py.md) |
| [kubernetes/ci-cd/config/check.py](../../srcs/kubernetes/ci-cd/config/check.py) | [입력과 참조](kubernetes/ci-cd/config/check.py.md) |
| [kubernetes/ci-cd/config/gitops_check.py](../../srcs/kubernetes/ci-cd/config/gitops_check.py) | [입력과 참조](kubernetes/ci-cd/config/gitops_check.py.md) |
| [kubernetes/ci-cd/config/check.sh](../../srcs/kubernetes/ci-cd/config/check.sh) | [서비스 설정 검사 진입점](kubernetes/ci-cd/config/check.sh.md) |
| [kubernetes/ci-cd/config/contracts.yaml](../../srcs/kubernetes/ci-cd/config/contracts.yaml) | [입력과 참조](kubernetes/ci-cd/config/contracts.yaml.md) |
| [kubernetes/ci-cd/config/observed-20261217/bindings.yaml](../../srcs/kubernetes/ci-cd/config/observed-20261217/bindings.yaml) | [입력과 참조](kubernetes/ci-cd/config/observed-20261217/bindings.yaml.md) |
| [kubernetes/ci-cd/config/observed-20261217/kustomization.yaml](../../srcs/kubernetes/ci-cd/config/observed-20261217/kustomization.yaml) | [입력과 참조](kubernetes/ci-cd/config/observed-20261217/kustomization.yaml.md) |
| [kubernetes/ci-cd/config/README.md](../../srcs/kubernetes/ci-cd/config/README.md) | [입력과 참조](kubernetes/ci-cd/config/README.md.md) |
| [kubernetes/ci-cd/config/tests/test_config.py](../../srcs/kubernetes/ci-cd/config/tests/test_config.py) | [입력과 참조](kubernetes/ci-cd/config/tests/test_config.py.md) |
| [kubernetes/ci-cd/config/tests/test_versions.py](../../srcs/kubernetes/ci-cd/config/tests/test_versions.py) | [입력과 참조](kubernetes/ci-cd/config/tests/test_versions.py.md) |
| [kubernetes/ci-cd/config/versions.md](../../srcs/kubernetes/ci-cd/config/versions.md) | [입력과 참조](kubernetes/ci-cd/config/versions.md.md) |
| [kubernetes/ci-cd/config/versions.py](../../srcs/kubernetes/ci-cd/config/versions.py) | [입력과 참조](kubernetes/ci-cd/config/versions.py.md) |
| [kubernetes/ci-cd/dispatcher/.gitattributes](../../srcs/kubernetes/ci-cd/dispatcher/.gitattributes) | [입력과 참조](kubernetes/ci-cd/dispatcher/.gitattributes.md) |
| [kubernetes/ci-cd/dispatcher/preflight.py](../../srcs/kubernetes/ci-cd/dispatcher/preflight.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/preflight.py.md) |
| [kubernetes/ci-cd/dispatcher/pinned_inputs.py](../../srcs/kubernetes/ci-cd/dispatcher/pinned_inputs.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/pinned_inputs.py.md) |
| [kubernetes/ci-cd/dispatcher/build-image.sh](../../srcs/kubernetes/ci-cd/dispatcher/build-image.sh) | [입력과 참조](kubernetes/ci-cd/dispatcher/build-image.sh.md) |
| [kubernetes/ci-cd/dispatcher/check_dags.py](../../srcs/kubernetes/ci-cd/dispatcher/check_dags.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/check_dags.py.md) |
| [kubernetes/ci-cd/dispatcher/checks.py](../../srcs/kubernetes/ci-cd/dispatcher/checks.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/checks.py.md) |
| [kubernetes/ci-cd/dispatcher/ci.py](../../srcs/kubernetes/ci-cd/dispatcher/ci.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/ci.py.md) |
| [kubernetes/ci-cd/dispatcher/data_checks.py](../../srcs/kubernetes/ci-cd/dispatcher/data_checks.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/data_checks.py.md) |
| [kubernetes/ci-cd/dispatcher/data_gate.py](../../srcs/kubernetes/ci-cd/dispatcher/data_gate.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/data_gate.py.md) |
| [kubernetes/ci-cd/dispatcher/detect_changes.py](../../srcs/kubernetes/ci-cd/dispatcher/detect_changes.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/detect_changes.py.md) |
| [kubernetes/ci-cd/dispatcher/batch-agent.yaml](../../srcs/kubernetes/ci-cd/dispatcher/batch-agent.yaml) | [입력과 참조](kubernetes/ci-cd/dispatcher/batch-agent.yaml.md) |
| [kubernetes/ci-cd/dispatcher/plan-agent.yaml](../../srcs/kubernetes/ci-cd/dispatcher/plan-agent.yaml) | [입력과 참조](kubernetes/ci-cd/dispatcher/plan-agent.yaml.md) |
| [kubernetes/ci-cd/dispatcher/plan-ledger-agent.yaml](../../srcs/kubernetes/ci-cd/dispatcher/plan-ledger-agent.yaml) | [입력과 참조](kubernetes/ci-cd/dispatcher/plan-ledger-agent.yaml.md) |
| [kubernetes/ci-cd/dispatcher/publish.sh](../../srcs/kubernetes/ci-cd/dispatcher/publish.sh) | [입력과 참조](kubernetes/ci-cd/dispatcher/publish.sh.md) |
| [kubernetes/ci-cd/dispatcher/pull-model-base.sh](../../srcs/kubernetes/ci-cd/dispatcher/pull-model-base.sh) | [입력과 참조](kubernetes/ci-cd/dispatcher/pull-model-base.sh.md) |
| [kubernetes/ci-cd/dispatcher/redis-tests.sh](../../srcs/kubernetes/ci-cd/dispatcher/redis-tests.sh) | [입력과 참조](kubernetes/ci-cd/dispatcher/redis-tests.sh.md) |
| [kubernetes/ci-cd/dispatcher/README.md](../../srcs/kubernetes/ci-cd/dispatcher/README.md) | [입력과 참조](kubernetes/ci-cd/dispatcher/README.md.md) |
| [kubernetes/ci-cd/dispatcher/requirements.txt](../../srcs/kubernetes/ci-cd/dispatcher/requirements.txt) | [입력과 참조](kubernetes/ci-cd/dispatcher/requirements.txt.md) |
| [kubernetes/ci-cd/dispatcher/services.yaml](../../srcs/kubernetes/ci-cd/dispatcher/services.yaml) | [입력과 참조](kubernetes/ci-cd/dispatcher/services.yaml.md) |
| [kubernetes/ci-cd/dispatcher/smoke.sh](../../srcs/kubernetes/ci-cd/dispatcher/smoke.sh) | [입력과 참조](kubernetes/ci-cd/dispatcher/smoke.sh.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_ci.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_ci.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_ci.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_data_gate.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_data_gate.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_data_gate.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_preflight.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_preflight.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_preflight.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_pinned_inputs.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_pinned_inputs.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_pinned_inputs.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_detect_changes.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_detect_changes.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_detect_changes.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_harness_selection.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_harness_selection.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_harness_selection.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_model_compatibility.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_model_compatibility.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_model_compatibility.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_model_http.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_model_http.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_model_http.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_release.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_release.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_release.py.md) |
| [kubernetes/ci-cd/dispatcher/tests/test_stream_release.py](../../srcs/kubernetes/ci-cd/dispatcher/tests/test_stream_release.py) | [입력과 참조](kubernetes/ci-cd/dispatcher/tests/test_stream_release.py.md) |
| [kubernetes/ci-cd/frontend/browser/catalog.sql](../../srcs/kubernetes/ci-cd/frontend/browser/catalog.sql) | [입력과 참조](kubernetes/ci-cd/frontend/browser/catalog.sql.md) |
| [kubernetes/ci-cd/frontend/browser/compose.yaml](../../srcs/kubernetes/ci-cd/frontend/browser/compose.yaml) | [입력과 참조](kubernetes/ci-cd/frontend/browser/compose.yaml.md) |
| [kubernetes/ci-cd/frontend/browser/run.sh](../../srcs/kubernetes/ci-cd/frontend/browser/run.sh) | [입력과 참조](kubernetes/ci-cd/frontend/browser/run.sh.md) |
| [kubernetes/ci-cd/frontend/browser/test_storefront_browser.py](../../srcs/kubernetes/ci-cd/frontend/browser/test_storefront_browser.py) | [입력과 참조](kubernetes/ci-cd/frontend/browser/test_storefront_browser.py.md) |
| [kubernetes/ci-cd/frontend/Jenkinsfile](../../srcs/kubernetes/ci-cd/frontend/Jenkinsfile) | [입력과 참조](kubernetes/ci-cd/frontend/Jenkinsfile.md) |
| [kubernetes/ci-cd/frontend/run-tests.sh](../../srcs/kubernetes/ci-cd/frontend/run-tests.sh) | [입력과 참조](kubernetes/ci-cd/frontend/run-tests.sh.md) |
| [kubernetes/ci-cd/frontend/test_storefront_ci.py](../../srcs/kubernetes/ci-cd/frontend/test_storefront_ci.py) | [입력과 참조](kubernetes/ci-cd/frontend/test_storefront_ci.py.md) |
| [kubernetes/ci-cd/frontend/web-agent.yaml](../../srcs/kubernetes/ci-cd/frontend/web-agent.yaml) | [입력과 참조](kubernetes/ci-cd/frontend/web-agent.yaml.md) |
| [kubernetes/ci-cd/frontend/web-browser-agent.yaml](../../srcs/kubernetes/ci-cd/frontend/web-browser-agent.yaml) | [입력과 참조](kubernetes/ci-cd/frontend/web-browser-agent.yaml.md) |
| [kubernetes/ci-cd/jenkins.yaml](../../srcs/kubernetes/ci-cd/jenkins.yaml) | [입력과 참조](kubernetes/ci-cd/jenkins.yaml.md) |
| [kubernetes/ci-cd/ml/Dockerfile](../../srcs/kubernetes/ci-cd/ml/Dockerfile) | [ML 학습 이미지 의존성](kubernetes/ci-cd/ml/Dockerfile.md) |
| [kubernetes/ci-cd/ml/Jenkinsfile](../../srcs/kubernetes/ci-cd/ml/Jenkinsfile) | [ML 단독 검사 파이프라인](kubernetes/ci-cd/ml/Jenkinsfile.md) |
| [kubernetes/ci-cd/ml/ml-build-agent.yaml](../../srcs/kubernetes/ci-cd/ml/ml-build-agent.yaml) | [ML 단독 빌드 에이전트](kubernetes/ci-cd/ml/ml-build-agent.yaml.md) |
| [kubernetes/ci-cd/ml/run-tests.sh](../../srcs/kubernetes/ci-cd/ml/run-tests.sh) | [ML 소스 검사](kubernetes/ci-cd/ml/run-tests.sh.md) |
| [kubernetes/ci-cd/README.md](../../srcs/kubernetes/ci-cd/README.md) | [입력과 참조](kubernetes/ci-cd/README.md.md) |

## kubernetes/conversion-request-worker

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/conversion-request-worker/deployment.yaml](../../srcs/kubernetes/conversion-request-worker/deployment.yaml) | [입력과 참조](kubernetes/conversion-request-worker/deployment.yaml.md) |
| [kubernetes/conversion-request-worker/kustomization.yaml](../../srcs/kubernetes/conversion-request-worker/kustomization.yaml) | [입력과 참조](kubernetes/conversion-request-worker/kustomization.yaml.md) |
| [kubernetes/conversion-request-worker/README.md](../../srcs/kubernetes/conversion-request-worker/README.md) | [입력과 참조](kubernetes/conversion-request-worker/README.md.md) |

## kubernetes/day-close

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/day-close/kustomization.yaml](../../srcs/kubernetes/day-close/kustomization.yaml) | [입력과 참조](kubernetes/day-close/kustomization.yaml.md) |

## kubernetes/delta

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/delta/kustomization.yaml](../../srcs/kubernetes/delta/kustomization.yaml) | [입력과 참조](kubernetes/delta/kustomization.yaml.md) |

## kubernetes/discord-notifier

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/discord-notifier/components.yaml](../../srcs/kubernetes/discord-notifier/components.yaml) | [입력과 참조](kubernetes/discord-notifier/components.yaml.md) |
| [kubernetes/discord-notifier/kustomization.yaml](../../srcs/kubernetes/discord-notifier/kustomization.yaml) | [입력과 참조](kubernetes/discord-notifier/kustomization.yaml.md) |
| [kubernetes/discord-notifier/notifier.py](../../srcs/kubernetes/discord-notifier/notifier.py) | [입력과 참조](kubernetes/discord-notifier/notifier.py.md) |
| [kubernetes/discord-notifier/embed/bridge.py](../../srcs/kubernetes/discord-notifier/embed/bridge.py) | [입력과 참조](kubernetes/discord-notifier/embed/bridge.py.md) |
| [kubernetes/discord-notifier/embed/cards.py](../../srcs/kubernetes/discord-notifier/embed/cards.py) | [입력과 참조](kubernetes/discord-notifier/embed/cards.py.md) |
| [kubernetes/discord-notifier/embed/kustomization.yaml](../../srcs/kubernetes/discord-notifier/embed/kustomization.yaml) | [입력과 참조](kubernetes/discord-notifier/embed/kustomization.yaml.md) |
| [kubernetes/discord-notifier/embed/state.py](../../srcs/kubernetes/discord-notifier/embed/state.py) | [입력과 참조](kubernetes/discord-notifier/embed/state.py.md) |
| [kubernetes/discord-notifier/test_cards.py](../../srcs/kubernetes/discord-notifier/test_cards.py) | [입력과 참조](kubernetes/discord-notifier/test_cards.py.md) |

## kubernetes/frontend

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/frontend/kustomization.yaml](../../srcs/kubernetes/frontend/kustomization.yaml) | [입력과 참조](kubernetes/frontend/kustomization.yaml.md) |
| [kubernetes/frontend/pdb.yaml](../../srcs/kubernetes/frontend/pdb.yaml) | [입력과 참조](kubernetes/frontend/pdb.yaml.md) |

## kubernetes/grafana

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/grafana/dashboards/postgres-connections.json](../../srcs/kubernetes/grafana/dashboards/postgres-connections.json) | [입력과 참조](kubernetes/grafana/dashboards/postgres-connections.json.md) |
| [kubernetes/grafana/dashboards/demo-monitoring.json](../../srcs/kubernetes/grafana/dashboards/demo-monitoring.json) | [입력과 참조](kubernetes/grafana/dashboards/demo-monitoring.json.md) |
| [kubernetes/grafana/dashboards/app-groups.json](../../srcs/kubernetes/grafana/dashboards/app-groups.json) | [입력과 참조](kubernetes/grafana/dashboards/app-groups.json.md) |
| [kubernetes/grafana/dashboards/aws.json](../../srcs/kubernetes/grafana/dashboards/aws.json) | [입력과 참조](kubernetes/grafana/dashboards/aws.json.md) |
| [kubernetes/grafana/dashboards/onprem.json](../../srcs/kubernetes/grafana/dashboards/onprem.json) | [입력과 참조](kubernetes/grafana/dashboards/onprem.json.md) |
| [kubernetes/grafana/dashboards/overview.json](../../srcs/kubernetes/grafana/dashboards/overview.json) | [입력과 참조](kubernetes/grafana/dashboards/overview.json.md) |
| [kubernetes/grafana/dashboards/vm-detail.json](../../srcs/kubernetes/grafana/dashboards/vm-detail.json) | [입력과 참조](kubernetes/grafana/dashboards/vm-detail.json.md) |
| [kubernetes/grafana/dashboards/vms.json](../../srcs/kubernetes/grafana/dashboards/vms.json) | [입력과 참조](kubernetes/grafana/dashboards/vms.json.md) |
| [kubernetes/grafana/dashboards/workloads.json](../../srcs/kubernetes/grafana/dashboards/workloads.json) | [입력과 참조](kubernetes/grafana/dashboards/workloads.json.md) |
| [kubernetes/grafana/kustomization.yaml](../../srcs/kubernetes/grafana/kustomization.yaml) | [입력과 참조](kubernetes/grafana/kustomization.yaml.md) |
| [kubernetes/grafana/dashboards/recommendation.json](../../srcs/kubernetes/grafana/dashboards/recommendation.json) | [입력과 참조](kubernetes/grafana/dashboards/recommendation.json.md) |

## kubernetes/mlflow

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/mlflow/kustomization.yaml](../../srcs/kubernetes/mlflow/kustomization.yaml) | [입력과 참조](kubernetes/mlflow/kustomization.yaml.md) |

## kubernetes/onprem

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/onprem/conversion-models-pvc.yaml](../../srcs/kubernetes/onprem/conversion-models-pvc.yaml) | [입력과 참조](kubernetes/onprem/conversion-models-pvc.yaml.md) |
| [kubernetes/onprem/delta-state-nfs.yaml](../../srcs/kubernetes/onprem/delta-state-nfs.yaml) | [입력과 참조](kubernetes/onprem/delta-state-nfs.yaml.md) |
| [kubernetes/onprem/pipeline-config.yaml](../../srcs/kubernetes/onprem/pipeline-config.yaml) | [입력과 참조](kubernetes/onprem/pipeline-config.yaml.md) |
| [kubernetes/onprem/redis-consumer-run.yaml](../../srcs/kubernetes/onprem/redis-consumer-run.yaml) | [입력과 참조](kubernetes/onprem/redis-consumer-run.yaml.md) |

## kubernetes/overlays

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/overlays/spark-nov-full/.dockerignore](../../srcs/kubernetes/overlays/spark-nov-full/.dockerignore) | [입력과 참조](kubernetes/overlays/spark-nov-full/.dockerignore.md) |
| [kubernetes/overlays/spark-nov-full/.gitattributes](../../srcs/kubernetes/overlays/spark-nov-full/.gitattributes) | [입력과 참조](kubernetes/overlays/spark-nov-full/.gitattributes.md) |
| [kubernetes/overlays/spark-nov-full/decision-patch.yaml](../../srcs/kubernetes/overlays/spark-nov-full/decision-patch.yaml) | [입력과 참조](kubernetes/overlays/spark-nov-full/decision-patch.yaml.md) |
| [kubernetes/overlays/replay-283-1218/decision.yaml](../../srcs/kubernetes/overlays/replay-283-1218/decision.yaml) | [입력과 참조](kubernetes/overlays/replay-283-1218/decision.yaml.md) |
| [kubernetes/overlays/replay-283-1218/decision-nfs.yaml](../../srcs/kubernetes/overlays/replay-283-1218/decision-nfs.yaml) | [입력과 참조](kubernetes/overlays/replay-283-1218/decision-nfs.yaml.md) |
| [kubernetes/overlays/replay-283-1218/decision-pins.yaml](../../srcs/kubernetes/overlays/replay-283-1218/decision-pins.yaml) | [입력과 참조](kubernetes/overlays/replay-283-1218/decision-pins.yaml.md) |
| [kubernetes/overlays/replay-283-1218/kustomization.yaml](../../srcs/kubernetes/overlays/replay-283-1218/kustomization.yaml) | [입력과 참조](kubernetes/overlays/replay-283-1218/kustomization.yaml.md) |
| [kubernetes/overlays/spark-nov-full/decision.patch](../../srcs/kubernetes/overlays/spark-nov-full/decision.patch) | [입력과 참조](kubernetes/overlays/spark-nov-full/decision.patch.md) |
| [kubernetes/overlays/spark-nov-full/Dockerfile](../../srcs/kubernetes/overlays/spark-nov-full/Dockerfile) | [입력과 참조](kubernetes/overlays/spark-nov-full/Dockerfile.md) |
| [kubernetes/overlays/spark-nov-full/executor.yaml](../../srcs/kubernetes/overlays/spark-nov-full/executor.yaml) | [입력과 참조](kubernetes/overlays/spark-nov-full/executor.yaml.md) |
| [kubernetes/overlays/spark-nov-full/kustomization.yaml](../../srcs/kubernetes/overlays/spark-nov-full/kustomization.yaml) | [입력과 참조](kubernetes/overlays/spark-nov-full/kustomization.yaml.md) |
| [kubernetes/overlays/spark-nov-full/prepare_patch.py](../../srcs/kubernetes/overlays/spark-nov-full/prepare_patch.py) | [입력과 참조](kubernetes/overlays/spark-nov-full/prepare_patch.py.md) |
| [kubernetes/overlays/spark-nov-full/README.md](../../srcs/kubernetes/overlays/spark-nov-full/README.md) | [입력과 참조](kubernetes/overlays/spark-nov-full/README.md.md) |
| [kubernetes/overlays/spark-nov-full/runtime.sha256](../../srcs/kubernetes/overlays/spark-nov-full/runtime.sha256) | [입력과 참조](kubernetes/overlays/spark-nov-full/runtime.sha256.md) |

## kubernetes/prometheus

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/prometheus/redis-lag.yaml](../../srcs/kubernetes/prometheus/redis-lag.yaml) | [입력과 참조](kubernetes/prometheus/redis-lag.yaml.md) |
| [kubernetes/prometheus/metrics-services.yaml](../../srcs/kubernetes/prometheus/metrics-services.yaml) | [입력과 참조](kubernetes/prometheus/metrics-services.yaml.md) |
| [kubernetes/prometheus/kustomization.yaml](../../srcs/kubernetes/prometheus/kustomization.yaml) | [입력과 참조](kubernetes/prometheus/kustomization.yaml.md) |
| [kubernetes/prometheus/alertmanager.yaml](../../srcs/kubernetes/prometheus/alertmanager.yaml) | [입력과 참조](kubernetes/prometheus/alertmanager.yaml.md) |
| [kubernetes/prometheus/alertmanager-discord.yaml](../../srcs/kubernetes/prometheus/alertmanager-discord.yaml) | [입력과 참조](kubernetes/prometheus/alertmanager-discord.yaml.md) |
| [kubernetes/prometheus/kube-state-metrics.yaml](../../srcs/kubernetes/prometheus/kube-state-metrics.yaml) | [입력과 참조](kubernetes/prometheus/kube-state-metrics.yaml.md) |
| [kubernetes/prometheus/redis_lag.py](../../srcs/kubernetes/prometheus/redis_lag.py) | [입력과 참조](kubernetes/prometheus/redis_lag.py.md) |
| [kubernetes/prometheus/data-alerts/alert-policy.local.json](../../srcs/kubernetes/prometheus/data-alerts/alert-policy.local.json) | [입력과 참조](kubernetes/prometheus/data-alerts/alert-policy.local.json.md) |
| [kubernetes/prometheus/data-alerts/alert_policy.py](../../srcs/kubernetes/prometheus/data-alerts/alert_policy.py) | [입력과 참조](kubernetes/prometheus/data-alerts/alert_policy.py.md) |
| [kubernetes/prometheus/data-alerts/components.yaml](../../srcs/kubernetes/prometheus/data-alerts/components.yaml) | [입력과 참조](kubernetes/prometheus/data-alerts/components.yaml.md) |
| [kubernetes/prometheus/data-alerts/dispatch.py](../../srcs/kubernetes/prometheus/data-alerts/dispatch.py) | [입력과 참조](kubernetes/prometheus/data-alerts/dispatch.py.md) |
| [kubernetes/prometheus/data-alerts/drift_monitor.py](../../srcs/kubernetes/prometheus/data-alerts/drift_monitor.py) | [입력과 참조](kubernetes/prometheus/data-alerts/drift_monitor.py.md) |
| [kubernetes/prometheus/data-alerts/kustomization.yaml](../../srcs/kubernetes/prometheus/data-alerts/kustomization.yaml) | [입력과 참조](kubernetes/prometheus/data-alerts/kustomization.yaml.md) |
| [kubernetes/prometheus/data-alerts/local-limits.json](../../srcs/kubernetes/prometheus/data-alerts/local-limits.json) | [입력과 참조](kubernetes/prometheus/data-alerts/local-limits.json.md) |
| [kubernetes/prometheus/data-alerts/quality_summary.py](../../srcs/kubernetes/prometheus/data-alerts/quality_summary.py) | [입력과 참조](kubernetes/prometheus/data-alerts/quality_summary.py.md) |
| [kubernetes/prometheus/data-alerts/submit.py](../../srcs/kubernetes/prometheus/data-alerts/submit.py) | [입력과 참조](kubernetes/prometheus/data-alerts/submit.py.md) |
| [kubernetes/prometheus/purchase/components.yaml](../../srcs/kubernetes/prometheus/purchase/components.yaml) | [입력과 참조](kubernetes/prometheus/purchase/components.yaml.md) |
| [kubernetes/prometheus/purchase/exporter.py](../../srcs/kubernetes/prometheus/purchase/exporter.py) | [입력과 참조](kubernetes/prometheus/purchase/exporter.py.md) |
| [kubernetes/prometheus/purchase/kustomization.yaml](../../srcs/kubernetes/prometheus/purchase/kustomization.yaml) | [입력과 참조](kubernetes/prometheus/purchase/kustomization.yaml.md) |

## kubernetes/redis-consumer

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/redis-consumer/recover-lost-db0.py](../../srcs/kubernetes/redis-consumer/recover-lost-db0.py) | [입력과 참조](kubernetes/redis-consumer/recover-lost-db0.py.md) |
| [kubernetes/redis-consumer/recovery-watcher.yaml](../../srcs/kubernetes/redis-consumer/recovery-watcher.yaml) | [입력과 참조](kubernetes/redis-consumer/recovery-watcher.yaml.md) |
| [kubernetes/redis-consumer/verify-saved-restart.py](../../srcs/kubernetes/redis-consumer/verify-saved-restart.py) | [입력과 참조](kubernetes/redis-consumer/verify-saved-restart.py.md) |

## kubernetes/replay

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/replay/kustomization.yaml](../../srcs/kubernetes/replay/kustomization.yaml) | [입력과 참조](kubernetes/replay/kustomization.yaml.md) |

## kubernetes/spark

| 소스·설정 | 라우팅 문서 |
|---|---|
| [kubernetes/spark/kustomization.yaml](../../srcs/kubernetes/spark/kustomization.yaml) | [입력과 참조](kubernetes/spark/kustomization.yaml.md) |

## support/rustfs

| 소스·설정 | 라우팅 문서 |
|---|---|
| [support/rustfs/airflow-retraining-policy.json](../../srcs/support/rustfs/airflow-retraining-policy.json) | [입력과 참조](support/rustfs/airflow-retraining-policy.json.md) |
| [support/rustfs/backup-s3.conf](../../srcs/support/rustfs/backup-s3.conf) | [입력과 참조](support/rustfs/backup-s3.conf.md) |
| [support/rustfs/compose.backup-tls.yaml](../../srcs/support/rustfs/compose.backup-tls.yaml) | [입력과 참조](support/rustfs/compose.backup-tls.yaml.md) |
| [support/rustfs/compose.yaml](../../srcs/support/rustfs/compose.yaml) | [입력과 참조](support/rustfs/compose.yaml.md) |
| [support/rustfs/fallback-publisher-policy.json](../../srcs/support/rustfs/fallback-publisher-policy.json) | [입력과 참조](support/rustfs/fallback-publisher-policy.json.md) |
| [support/rustfs/rec-model-serving-policy.json](../../srcs/support/rustfs/rec-model-serving-policy.json) | [입력과 참조](support/rustfs/rec-model-serving-policy.json.md) |
| [support/rustfs/team5-conversion-model-read.json](../../srcs/support/rustfs/team5-conversion-model-read.json) | [입력과 참조](support/rustfs/team5-conversion-model-read.json.md) |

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

### 홈 추천 탐색 배포 설정

- [frontend/kustomization.yaml](kubernetes/frontend/kustomization.yaml.md)
- [backend/kustomization.yaml](kubernetes/backend/kustomization.yaml.md)
- [ci-cd/config/contracts.yaml](kubernetes/ci-cd/config/contracts.yaml.md)
- [ci-cd/config/check.py](kubernetes/ci-cd/config/check.py.md)

## vm/monitoring

| 소스 | 문서 |
|---|---|
| [vm/monitoring/team5-pg-connections.service](../../srcs/vm/monitoring/team5-pg-connections.service) | [입력과 참조](vm/monitoring/team5-pg-connections.service.md) |
| [vm/monitoring/team5-pg-connections.sh](../../srcs/vm/monitoring/team5-pg-connections.sh) | [입력과 참조](vm/monitoring/team5-pg-connections.sh.md) |
| [vm/monitoring/team5-pg-connections.timer](../../srcs/vm/monitoring/team5-pg-connections.timer) | [입력과 참조](vm/monitoring/team5-pg-connections.timer.md) |
| [vm/monitoring/team5-storage-restarts.py](../../srcs/vm/monitoring/team5-storage-restarts.py) | [입력과 참조](vm/monitoring/team5-storage-restarts.py.md) |
| [vm/monitoring/team5-storage-restarts@.service](../../srcs/vm/monitoring/team5-storage-restarts@.service) | [입력과 참조](vm/monitoring/team5-storage-restarts@.service.md) |
| [vm/monitoring/team5-storage-restarts@.timer](../../srcs/vm/monitoring/team5-storage-restarts@.timer) | [입력과 참조](vm/monitoring/team5-storage-restarts@.timer.md) |
