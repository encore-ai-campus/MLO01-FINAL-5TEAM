# #338 GitOps 이관 대상 목록 (11-1)

기준은 infra;#338 작업 트리 fcceff0과 로컬 origin/dev 94cecde이다. Git 추적 파일과 무시되지 않은 미추적 파일을 포함한다. 배포 상태는 확인하지 않았다.

YAML 186개, 확장자 없는 Kustomization 1개, Ansible Jinja 템플릿 3개를 검토했다. Compose 두 파일의 !override는 구문 트리로 확인했다. Jinja는 렌더링 전 템플릿으로 분류했다.

| 범위 | 이관 후보 | 기존 저장소 유지 | 조건 확인까지 보류 |
|---|---:|---:|---:|
| 전체 | 39 | 111 | 40 |
| Kubernetes 하위 | 39 | 19 | 40 |

## 이관 전 확인할 사항

- 이관은 배포 원본의 최종 관리 위치를 뜻한다. 첫 복사 전 dev 변경과 운영 설정을 대조하고 전환 검증 후 중복 원본을 정리한다. 개발 저장소의 CI 검사와 경로 참조도 함께 전환한다.
- 웹·API는 dev의 Headless Service와 Envoy 구성을 반영한다. Airflow 학습 이미지와 gitCommit은 한 쌍으로 관리한다. DAG와 복구 도구는 개발 저장소에서 검증한 버전을 GitOps 렌더링 입력에 제공한다.
- 일반 Application 13개 중 Spark Operator는 Helm 차트 버전과 Git values 소스를 구분한다. 두 SparkApplication은 각자의 directory.include를 유지한다. pending 5개는 자동 등록에서 제외한다.
- Spark Deployment와 Operator의 동시 소유를 피한다. spark/resources.yaml과 delta/storage.yaml은 각 폴더의 Kustomize 리소스 목록 밖에 있다. overlays/spark-nov-full/executor.yaml도 별도 입력 경로를 확인한다.
- Redis 복구 YAML에는 정지된 템플릿과 매분 예약된 별도 CronJob이 있다. replay와 day-close는 Job 자체를 즉시 실행하지 않도록 템플릿 ConfigMap만 렌더링한다.
- onprem/redis-consumer-run.yaml은 Ansible 토픽 생성과 CI 검사에서도 참조한다. PV·PVC와 실행 ID, 체크포인트 및 배포 잠금의 실시간 값은 자동 덮어쓰기에서 제외한다. Secret 값은 복사하지 않는다.
- 기존 GitOps 미리보기는 단일 저장소의 deploy 브랜치를 읽는다. 분리 저장소 main을 사용하려면 개발 커밋과 배포 기준 커밋을 따로 확인하고 신규 경로를 연결해야 한다.

## 로컬 origin/dev와의 차이

A는 dev에만 존재, M은 두 커밋의 내용 차이, D는 작업 브랜치에만 존재한다. 미커밋 ml-build-agent.yaml은 CI 유지 대상으로 분류했다.

- A `infra/srcs/ansible/playbooks/kubernetes-node-monitor.yml`
- M `infra/srcs/kubernetes/airflow/worker-release.yaml`
- M `infra/srcs/kubernetes/backend/deployment.yaml`
- M `infra/srcs/kubernetes/backend/kustomization.yaml`
- A `infra/srcs/kubernetes/backend/service-headless.yaml`
- M `infra/srcs/kubernetes/cart-worker/deployment.yaml`
- M `infra/srcs/kubernetes/ci-cd/argocd/release-lock.yaml`
- A `infra/srcs/kubernetes/cloudflared/config/envoy.yaml`
- M `infra/srcs/kubernetes/cloudflared/deployment.yaml`
- A `infra/srcs/kubernetes/cloudflared/kustomization.yaml`
- M `infra/srcs/kubernetes/conversion-request-worker/deployment.yaml`
- A `infra/srcs/kubernetes/frontend/config/envoy.yaml`
- M `infra/srcs/kubernetes/frontend/deployment.yaml`
- M `infra/srcs/kubernetes/frontend/kustomization.yaml`
- A `infra/srcs/kubernetes/frontend/service-headless.yaml`
- D `infra/srcs/support/stream-release/compose.yaml`
- M `web/compose.recommendations.yaml`

## ConfigMap 생성에 필요한 YAML 외 입력

아래 파일은 현재 Kustomize가 직접 참조한다. 경로와 파일의 존재를 확인했다.

- `airflow/kustomization.yaml` → `airflow/dags/common_model_retraining.py`
- `airflow/kustomization.yaml` → `airflow/dags/replay_automation.py`
- `airflow/kustomization.yaml` → `airflow/dags/rustfs_d_backup_daily.py`
- `discord-notifier/kustomization.yaml` → `discord-notifier/notifier.py`
- `grafana/kustomization.yaml` → `grafana/dashboards/overview.json`
- `grafana/kustomization.yaml` → `grafana/dashboards/onprem.json`
- `grafana/kustomization.yaml` → `grafana/dashboards/app-groups.json`
- `grafana/kustomization.yaml` → `grafana/dashboards/aws.json`
- `grafana/kustomization.yaml` → `grafana/dashboards/vms.json`
- `grafana/kustomization.yaml` → `grafana/dashboards/vm-detail.json`
- `grafana/kustomization.yaml` → `grafana/dashboards/workloads.json`
- `redis-consumer/kustomization.yaml` → `redis-consumer/verify-saved-restart.py`
- `redis-consumer/kustomization.yaml` → `redis-consumer/recover-lost-db0.py`
- `redis-consumer/kustomization.yaml` → `redis-consumer/submit-recovery.py`

## 파일별 분류

경로는 개발 저장소 루트 기준이다.

| 파일 | 구성 | 분류 | 근거 |
|---|---|---|---|
| `data-pipeline/data06/compose.cluster-local-spark.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `data-pipeline/data06/compose.cluster.yaml` | Compose (!override) | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `data-pipeline/data06/compose.data03-isolated.yaml` | Compose (!override) | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `data-pipeline/data06/compose.redis-direct.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `data-pipeline/data06/compose.sentinel-test.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `data-pipeline/data06/compose.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `data-pipeline/data08/compose.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `data-pipeline/data09/events_contract.yaml` | 설정 | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `infra/srcs/ansible/inventories/onprem/backup-vars.example.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/inventories/onprem/hosts.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/kafka-replay-topics.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/kafka.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/kubernetes.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/onprem.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/postgresql/backup.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/postgresql/onprem.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/postgresql/postgresql-preflight.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/postgresql/postgresql.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/postgresql/verify-postgresql.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/preflight.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/redis.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/playbooks/verify-kafka.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/defaults/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/apply.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/configure.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/health.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/inspect.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/install.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/prepare.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/record.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/start.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/validate.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/tasks/verify.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/etcd/templates/etcd.yml.j2` | Jinja2 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/haproxy/defaults/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/haproxy/tasks/configure.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/haproxy/tasks/inspect.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/haproxy/tasks/install.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/haproxy/tasks/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/haproxy/tasks/service.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/haproxy/tasks/validate.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/haproxy/tasks/verify.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kafka/defaults/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kafka/tasks/health.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kafka/tasks/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kafka/tasks/refresh.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kafka/tasks/smoke.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kubernetes/defaults/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kubernetes/tasks/calico.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kubernetes/tasks/controlplane.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kubernetes/tasks/docker.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kubernetes/tasks/inspect.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kubernetes/tasks/prepare.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kubernetes/tasks/validate.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kubernetes/tasks/verify.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kubernetes/tasks/workers.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/kubernetes/templates/calico-installation.yml.j2` | Jinja2 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/defaults/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/apply.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/configure.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/dcs-check.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/dynamic.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/health.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/inspect.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/install.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/prepare.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/record.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/service.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/validate.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/tasks/verify.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/patroni/templates/patroni.yml.j2` | Jinja2 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/postgresql/defaults/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/postgresql/tasks/inspect.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/postgresql/tasks/install.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/postgresql/tasks/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/postgresql/tasks/validate.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/postgresql_backup/tasks/activate.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/postgresql_backup/tasks/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/redis/defaults/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/ansible/roles/redis/tasks/main.yml` | 설정 | 유지 | Ansible 자동화 |
| `infra/srcs/kubernetes/airflow/components.yaml` | ConfigMap, Service, Deployment | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/airflow/executor.yaml` | ServiceAccount, Role, RoleBinding, ConfigMap | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/airflow/kustomization.yaml` | Kustomization | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/airflow/task/kustomization.yaml` | Kustomization | 보류 | 학습과 별개인 태스크 이미지 자리표시자 교체 필요 |
| `infra/srcs/kubernetes/airflow/task/pod-template.yaml` | Pod | 보류 | 학습과 별개인 태스크 이미지 자리표시자 교체 필요 |
| `infra/srcs/kubernetes/airflow/worker-release.yaml` | ConfigMap | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/backend/deployment.yaml` | Deployment | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/backend/hpa.yaml` | HorizontalPodAutoscaler | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/backend/kustomization.yaml` | Kustomization | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/backend/pdb.yaml` | PodDisruptionBudget | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/backend/ranking-selection.yaml` | ConfigMap | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/backend/service.yaml` | Service | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/cart-worker/deployment.yaml` | Deployment | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/cart-worker/kustomization.yaml` | Kustomization | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/airflow-task-release.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/airflow.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/backend.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/cart-worker.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/cloudflared.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/conversion-request-worker.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/day-close.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/frontend.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/mlflow.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/replay.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/spark-decision.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/spark-delta.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/apps/spark-operator.yaml` | Application | 이관 | Application의 Git 주소·경로와 main 전환, 초기 등록은 별도 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/kustomization.yaml` | Kustomization | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/namespace.yaml` | Namespace | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/argocd/pending/delta.yaml` | Application | 보류 | 비활성 Application. 운영 방식 확정 전 동기화 제외 |
| `infra/srcs/kubernetes/ci-cd/argocd/pending/feedback-bronze-1216.yaml` | Application | 보류 | 비활성 Application. 운영 방식 확정 전 동기화 제외 |
| `infra/srcs/kubernetes/ci-cd/argocd/pending/redis-consumer.yaml` | Application | 보류 | 비활성 Application. 운영 방식 확정 전 동기화 제외 |
| `infra/srcs/kubernetes/ci-cd/argocd/pending/spark-nov-full.yaml` | Application | 보류 | 비활성 Application. 운영 방식 확정 전 동기화 제외 |
| `infra/srcs/kubernetes/ci-cd/argocd/pending/spark.yaml` | Application | 보류 | 비활성 Application. 운영 방식 확정 전 동기화 제외 |
| `infra/srcs/kubernetes/ci-cd/argocd/release-lock.yaml` | ConfigMap, ValidatingAdmissionPolicy, ValidatingAdmissionPolicyBinding | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/backend/api-agent.yaml` | Pod | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/backend/api-build-agent.yaml` | Pod | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/config/contracts.yaml` | 설정 | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/config/observed-20261217/bindings.yaml` | Deployment | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/config/observed-20261217/kustomization.yaml` | Component | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/dispatcher/cd-agent.yaml` | Pod | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/dispatcher/plan-agent.yaml` | Pod | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/dispatcher/rebuild/agent.yaml` | Pod | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/dispatcher/services.yaml` | 설정 | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/dispatcher/success-volumes.yaml` | PersistentVolume, PersistentVolumeClaim | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/frontend/browser/compose.yaml` | Compose | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/frontend/web-agent.yaml` | Pod | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/frontend/web-browser-agent.yaml` | Pod | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/jenkins.yaml` | Namespace, PersistentVolume, PersistentVolumeClaim, ServiceAccount, Role, RoleBinding, ConfigMap, Service, Deployment | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/ci-cd/ml/ml-build-agent.yaml` | Pod | 유지 | CI·검증 또는 초기 설치·배포 잠금 관리 |
| `infra/srcs/kubernetes/cloudflared/deployment.yaml` | Deployment | 보류 | dev의 Envoy·Kustomize 구성과 함께 이관 |
| `infra/srcs/kubernetes/conversion-request-worker/deployment.yaml` | Deployment | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/conversion-request-worker/kustomization.yaml` | Kustomization | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/day-close/job.yaml` | Job | 이관 | Job 템플릿 전용. ConfigMap 생성 경로만 동기화 |
| `infra/srcs/kubernetes/day-close/kustomization.yaml` | Kustomization | 이관 | Job 템플릿 전용. ConfigMap 생성 경로만 동기화 |
| `infra/srcs/kubernetes/delta/deployment.yaml` | ServiceAccount, Role, RoleBinding, Service, Deployment | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/delta/kustomization.yaml` | Kustomization | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/delta/storage.yaml` | ConfigMap | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/discord-notifier/components.yaml` | ServiceAccount, ClusterRole, ClusterRoleBinding, Role, RoleBinding, ConfigMap, Deployment | 보류 | 클러스터 범위·저장소·알림 권한과 Application 소유권 검토 |
| `infra/srcs/kubernetes/discord-notifier/kustomization.yaml` | Kustomization | 보류 | 클러스터 범위·저장소·알림 권한과 Application 소유권 검토 |
| `infra/srcs/kubernetes/feedback/deployment.yaml` | Deployment | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/feedback/kustomization.yaml` | Kustomization | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/frontend/deployment.yaml` | Deployment | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/frontend/hpa.yaml` | HorizontalPodAutoscaler | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/frontend/kustomization.yaml` | Kustomization | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/frontend/nginx-config.yaml` | ConfigMap | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/frontend/pdb.yaml` | PodDisruptionBudget | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/frontend/service.yaml` | Service | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/grafana/components.yaml` | ConfigMap, PersistentVolumeClaim, Deployment, Service | 보류 | 클러스터 범위·저장소·알림 권한과 Application 소유권 검토 |
| `infra/srcs/kubernetes/grafana/kustomization.yaml` | Kustomization | 보류 | 클러스터 범위·저장소·알림 권한과 Application 소유권 검토 |
| `infra/srcs/kubernetes/metrics-server/components.yaml` | ServiceAccount, ClusterRole, RoleBinding, ClusterRoleBinding, Service, Deployment, APIService | 보류 | 클러스터 범위·저장소·알림 권한과 Application 소유권 검토 |
| `infra/srcs/kubernetes/mlflow/components.yaml` | Deployment, Service | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/mlflow/kustomization.yaml` | Kustomization | 이관 | 서비스 배포 설정과 Kustomize 입력 |
| `infra/srcs/kubernetes/onprem/conversion-models-pvc.yaml` | PersistentVolumeClaim | 보류 | 환경별 저장소·실행 설정. 실제 참조와 소유자 확인 |
| `infra/srcs/kubernetes/onprem/delta-state-nfs.yaml` | PersistentVolume, PersistentVolumeClaim | 보류 | 환경별 저장소·실행 설정. 실제 참조와 소유자 확인 |
| `infra/srcs/kubernetes/onprem/pipeline-config.yaml` | ConfigMap | 보류 | 환경별 저장소·실행 설정. 실제 참조와 소유자 확인 |
| `infra/srcs/kubernetes/onprem/redis-consumer-run.yaml` | ConfigMap | 보류 | 환경별 저장소·실행 설정. 실제 참조와 소유자 확인 |
| `infra/srcs/kubernetes/overlays/spark-nov-full/decision-patch.yaml` | Deployment | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/overlays/spark-nov-full/executor.yaml` | Pod | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/overlays/spark-nov-full/kustomization.yaml` | Kustomization | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/process-exporter/components.yaml` | ConfigMap, DaemonSet | 보류 | 클러스터 범위·저장소·알림 권한과 Application 소유권 검토 |
| `infra/srcs/kubernetes/prometheus/alertmanager-discord.yaml` | ConfigMap | 보류 | 클러스터 범위·저장소·알림 권한과 Application 소유권 검토 |
| `infra/srcs/kubernetes/prometheus/components.yaml` | ServiceAccount, ClusterRole, ClusterRoleBinding, Role, RoleBinding, ConfigMap, PersistentVolumeClaim, Deployment, Service | 보류 | 클러스터 범위·저장소·알림 권한과 Application 소유권 검토 |
| `infra/srcs/kubernetes/prometheus/kube-state-metrics.yaml` | ServiceAccount, ClusterRole, ClusterRoleBinding, Deployment, Service | 보류 | 클러스터 범위·저장소·알림 권한과 Application 소유권 검토 |
| `infra/srcs/kubernetes/redis-consumer/deployment.yaml` | Deployment | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/redis-consumer/kustomization.yaml` | Kustomization | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/redis-consumer/recovery-db0-cronjob.yaml` | ServiceAccount, Role, RoleBinding, CronJob | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/redis-consumer/recovery-watcher.yaml` | Deployment | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/replay/job.yaml` | Job | 이관 | Job 템플릿 전용. ConfigMap 생성 경로만 동기화 |
| `infra/srcs/kubernetes/replay/kustomization.yaml` | Kustomization | 이관 | Job 템플릿 전용. ConfigMap 생성 경로만 동기화 |
| `infra/srcs/kubernetes/spark-operator/streaming/Kustomization` | Kustomization | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/spark-operator/streaming/decision.yaml` | SparkApplication | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/spark-operator/streaming/delta.yaml` | SparkApplication | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/spark-operator/test/pi.yaml` | SparkApplication | 유지 | 시험 전용 SparkApplication |
| `infra/srcs/kubernetes/spark-operator/values.yaml` | 설정 | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/spark/decision.yaml` | ServiceAccount, Role, RoleBinding, Service, Deployment | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/spark/kustomization.yaml` | Kustomization | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/kubernetes/spark/resources.yaml` | ConfigMap | 보류 | 실행 상태·프로필·동기화 주체 확정 후 이관 |
| `infra/srcs/support/compatibility/compose.integration.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `infra/srcs/support/compatibility/compose.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `infra/srcs/support/rustfs/compose.backup-tls.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `infra/srcs/support/rustfs/compose.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `infra/srcs/support/stream-release/compose.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `mlops/checks/version_stack.yaml` | 설정 | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `mlops/deploy/airflow/template.yaml` | ConfigMap, Deployment | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `mlops/deploy/mlflow/compose.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `web/compose.recommendations.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `web/compose.yaml` | Compose | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
| `web/monitoring/conversion-request-alerts.yml` | 설정 | 유지 | Compose·계약·검사 또는 개발용 템플릿 |
