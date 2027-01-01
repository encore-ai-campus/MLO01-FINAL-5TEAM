# #432 AWS 서버 구축, 프론트 진입 경로와 서버 모니터링

[VM 배포](onprem.md)와 [하이브리드](hybrid.md)는 기존 명령을 유지한다. 신규 AWS 환경에서는 아래 두 단계를 사용한다. 1절 이후의 개별 명령은 특정 작업을 따로 실행하거나 점검할 때 사용한다. 통합 실행에 성공한 작업을 다시 실행할 필요는 없다.

## 신규 클라우드 통합 실행

### 1차 서버 구축과 OIDC 공개키 게시

관리 Linux/WSL에서 1절의 SSH·도구와 1.2절의 AWS CLI 권한을 준비한다. `INV`에는 이번 #430 구축에서 생성한 전체 11대 인벤토리, `OIDC`에는 전용 OIDC 출력 JSON의 절대 경로를 지정한다. `BASE_VAULT`는 Git 외부에 암호화해 둔 Ansible Vault 파일이다. `onprem_db_admin_password`, `onprem_db_replication_password`, `redis_password`에 이번 클라우드용 값을 사용한다.

~~~bash
cd infra/srcs/ansible
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
bootstrap=(ansible-playbook -i "${INV:?}" playbooks/cloud-bootstrap.yml
           -e "cloud_oidc_file=${OIDC:?}" -e "@${BASE_VAULT:?}" --ask-vault-pass)
"${bootstrap[@]}" --tags contract &&
"${bootstrap[@]}"
~~~

[cloud-bootstrap.yml](../../srcs/ansible/playbooks/cloud-bootstrap.yml)은 `cloud.yml`로 서버·Kubernetes를 구축한 뒤 현재 클러스터의 Discovery와 JWKS를 게시하고 공개 경로를 확인한다. 게시만 재시도할 때는 1.2절을 사용한다. 공개키 회수는 별도 작업이다.

### Terraform에서 IAM 연결

#430에서 `bash infra.sh verify-oidc`로 발급자를 확인한 뒤 `bash infra.sh setup --identity`로 IAM을 구성하거나 기존 연동을 확인한다. Ansible은 Terraform을 실행하지 않는다. 같은 환경의 IAM 출력 JSON과 `ebs-csi-controller`를 포함해 새로 렌더링한 디렉터리를 받아 각각 `IDENTITY`와 `RENDER`에 지정한다.

### 2차 서비스 기반 설정

같은 작업 경로에서 5.1~5.2절의 `cloud_db_passwords`와 `cloud_app_secrets`를 담은 암호화 파일을 `APP_VAULT`에 지정한다. 1차의 Redis 비밀번호를 그대로 사용한다. 아래 오프라인 검사에는 로컬 Helm과 1.4절의 차트 파일 절대 경로 `CHART`가 필요하다.

~~~bash
setup=(ansible-playbook -i "${INV:?}" playbooks/cloud-setup.yml
       -e "cloud_oidc_file=${OIDC:?}" -e "cloud_identity_file=${IDENTITY:?}"
       -e "cloud_identity_dir=${RENDER:?}" -e "cloud_ebs_chart=${CHART:?}"
       -e "@${BASE_VAULT:?}" -e "@${APP_VAULT:?}" --ask-vault-pass)
# 신규 쇼핑몰은 승인된 GitOps apps/frontend/deployment.yaml의 절대 경로를 RELEASE에 지정한다.
setup+=(-e "cloud_frontend_release_file=${RELEASE:?}")
# 8.1절의 백업 활성화와 순차 재시작을 승인한 경우에만 다음 줄의 주석을 해제한다.
# setup+=(-e '{"cloud_setup_backup":true}')
"${setup[@]}" --tags contract &&
"${setup[@]}"
~~~

[cloud-setup.yml](../../srcs/ansible/playbooks/cloud-setup.yml)은 IAM·ServiceAccount → 앱 DB·pgvector → Secret 9개 → Kafka 토픽과 Python Live Decision → 선택적 Django 마이그레이션 → EBS CSI → NFS·PV/PVC → 모니터링 순으로 진행한다. 6절의 최초 기동 조건을 먼저 확인한다. 모니터링은 `RENDER/prometheus-storage.yaml`을 사용한다. 백업을 선택하면 마지막에 기존 Patroni 배포 절차로 WAL 아카이빙과 pgBackRest를 활성화한다. 기본 실행은 백업 설정을 변경하지 않는다.

두 단계 모두 전체 실행과 `--tags contract` 입력 검사만 지원한다. `--limit`, `--check`, 태그 생략으로 일부 작업만 실행하지 않는다. 실패 시 이미 완료한 작업은 유지된다. 개별 점검과 복원 훈련, GitOps 서비스 배포는 별도로 진행한다. 2절의 프론트와 Envoy는 백엔드 준비 후 배포한다.

### 쇼핑몰 초기화와 이미지 일치 확인

클라우드 PostgreSQL 역할은 기존 관리 대상에도 `catalog.product_display_names`를 추가하고 `rec_web`과 `rec_api`에 조회 권한을 준다. 구조나 소유자가 다르면 중단한다. 상품 행을 적재하거나 기존 표시명을 바꾸지 않는다.

`cloud_frontend_release_file`을 제공하면 2차에서 Secret 생성 직후 [Django Job](../../srcs/ansible/playbooks/cloud-django.yml)을 실행한다. 변수를 생략하면 기존 인프라 전용 절차를 유지한다. 승인된 GitOps 릴리스의 Django 이미지 다이제스트와 클라우드의 `frontend-env`, `team5-dockerhub`만 사용한다. 웹과 장바구니 워커를 시작하기 전에 작업을 끝낸다.

~~~bash
# 이미 기반 구축을 마쳤다면 Job만 실행할 수 있다.
job=(ansible-playbook -i "${INV:?}" playbooks/cloud-django.yml -e "cloud_frontend_release_file=${RELEASE:?}")
"${job[@]}" --tags contract && "${job[@]}"
~~~

입력 검사는 이미지 참조와 템플릿을 검사하며 실제 이미지의 내용은 Job에서 확인한다. Job은 클라우드 쓰기 DB, `web` 스키마, 마이그레이션 0010 및 결제 검사 명령을 확인하고, 계획 조회 → 미적용분 적용 → 미적용 여부와 결제 스키마 검사 순으로 실행한다. VM 방식의 `public.django_migrations` 이력이 남아 있으면 이력 분리를 막기 위해 중단한다. 실행마다 새 Job이 생성되며 동시 적용은 PostgreSQL 잠금으로 차단한다. 실패하면 출력된 Job 이름으로 `kubectl -n default logs job/<이름>`을 확인한다. 완료된 Job은 하루 뒤 정리된다.

2절의 `cloud-frontend.yml`에도 동일한 `-e "cloud_frontend_release_file=$RELEASE"`를 전달한다. 렌더링된 `django`나 `copy-static` 이미지가 다르면 배포 전에 중단하므로 #430의 프론트 렌더와 장바구니 워커가 승인된 릴리스를 사용하는지 확인한다.

## 1. 서버 준비

관리 Linux/WSL에서 Ansible, kubectl(Kustomize 포함), 배스천과 대상 VM 모두에 사용할 SSH 키 및 확인한 호스트 지문을 준비한다. #430에서 생성한 인벤토리와 검토한 frontend.yaml의 절대 경로를 각각 INV와 FRONT에 넣는다. 생성 폴더 전체를 적용하지 않는다.

### 신규 Cloud의 접속과 사양 검사

- [Cloud 그룹 설정](../../srcs/ansible/playbooks/group_vars/cloud.yml)은 SSH 소켓을 관리 사용자 홈의 `~/.team5-cloud-%C`에 만든다. `ANSIBLE_SSH_ARGS`에는 필요한 `-F`와 인증 옵션을 그대로 둔다. 긴 ControlPath를 별도로 지정할 필요가 없다.
- Ubuntu 24.04에서 2 GiB와 4 GiB EC2의 게스트 메모리는 각각 1911 MiB, 3844 MiB로 측정됐다. 해당 사양의 기본 하한은 명목 용량의 93%다. 나머지 사양은 기존 95% 하한을 쓴다. 상한과 호스트명·vCPU 검사는 유지한다.
- [DB 역할 검증](../../srcs/ansible/playbooks/postgresql/verify-postgresql.yml)은 검증된 Cloud DB가 자기 HAProxy의 사설 주소로 SQL을 실행해 쓰기와 읽기 대상을 확인한다. [cloud.yml](../../srcs/ansible/playbooks/cloud.yml)은 워커 4대에서 HAProxy 3대의 두 포트로 TCP 연결 24건을 확인한다. DB 간 5000·5001 개방이나 워커에 관리자 비밀번호 전달은 필요 없다.
- 기존 재시도용 `postgresql_proxy_probe_host`, `preflight_memory_tolerance_pct` 강제 지정과 임시 Redis 역할 경로를 제거하고 저장소 기본 설정으로 실행한다. Redis 8.2.11은 [Redis 공식 APT 키](https://redis.io/docs/latest/operate/oss_and_stack/install/install-stack/apt/)를 SHA-256으로 검증한 뒤 설치한다.

`frontend-nodeport`의 selector가 `app: frontend`인 이전 캐시는 계약 검사에서 거부된다. #430의 현재 cloud 렌더에서 `app: frontend-envoy`를 확인한다. `frontend-headless`는 `app: frontend`를 유지한다.

~~~bash
cd infra/srcs/ansible
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
: "${INV:?cloud hosts.generated.json 필요}" "${FRONT:?검토한 frontend.yaml 필요}"
ansible-playbook -i "$INV" playbooks/cloud-inventory.yml
ansible-playbook -i "$INV" playbooks/cloud-frontend.yml --tags contract -e "cloud_frontend_file=$FRONT"
~~~

위 두 명령은 원격 설치를 수행하지 않는다. [인벤토리 검사](../../srcs/ansible/playbooks/cloud-inventory.yml)는 cloud 11대 전체, 서비스 그룹과 PostgreSQL 01의 단일 Redis 배치를 요구한다. [프론트 플레이북](../../srcs/ansible/playbooks/cloud-frontend.yml)은 배포 전 두 Service와 네임스페이스를 검사한다.

### 구매 전환 워커

#430의 `backend-read` 렌더에는 `backend.yaml`과 `conversion-request-worker.yaml`이 함께 있어야 한다. `cloud-setup.yml`은 Kafka 준비 후 기존 Backend가 있으면 워커도 배포한다. 새 클러스터에서 Backend가 없으면 워커를 보류한다. 이때 Backend 배포와 S3 구매 전환 모델 게시를 마친 뒤 **같은 렌더 디렉터리**의 `frontend.yaml`로 `cloud-frontend.yml`을 실행하면 워커가 프론트보다 먼저 배포된다. 프론트 전용 렌더에는 이 단계를 적용하지 않는다.

모든 Backend 복제본의 `/internal/model-version/conversion_model`에서 HTTP 200과 동일한 버전 및 번들 SHA256을 확인한다. 토큰은 각 Pod 안에서만 읽는다. 확인에 실패하면 워커를 변경하지 않는다. 이미 실행 중인 워커는 자동 중지하지 않는다. 워커만 별도로 재시도하거나 검증할 때는 아래 명령을 사용한다.

~~~bash
worker=(ansible-playbook -i "${INV:?}" playbooks/cloud-conversion.yml -e "cloud_identity_dir=${RENDER:?}")
"${worker[@]}" --tags contract &&
"${worker[@]}" &&
"${worker[@]}" --tags verify
~~~

`contract`는 로컬에서 Kafka 3대와 배포 명세를 검사한다. `verify`는 모델과 워커의 배포 상태를 읽기 전용으로 확인한다. 실제 예측 저장과 Kafka 지연은 별도의 통합 시험에서 확인한다.

### 1.1 Kubernetes 발급자 설정과 초기 설치

#430의 전용 OIDC 스택을 준비한 뒤 관리 PC에서 `bash infra.sh output --mode oidc`의 전체 JSON을 저장한다. `OIDC`에 저장한 파일의 절대 경로를 지정한다. `oidc.value`의 전용 CloudFront 주소를 사용하며 쇼핑몰 주소는 허용하지 않는다. Terraform 상태 파일과 AWS 인증 정보는 전달하지 않는다.

[기반 구축](../../srcs/ansible/playbooks/cloud.yml)은 이 파일을 먼저 검사한 뒤 [기존 설치 순서](../../srcs/ansible/playbooks/onprem.yml)를 호출한다. 관리자·복제·Redis 비밀번호는 대화식 입력 또는 보호된 변수 파일로 전달하고 재실행 시 유지한다. 기존 클러스터에서 프론트만 배포할 때는 건너뛴다.

~~~bash
: "${OIDC:?Terraform OIDC 출력 JSON의 절대 경로 필요}"
ansible-playbook -i "$INV" playbooks/cloud-oidc.yml --tags contract -e "cloud_oidc_file=$OIDC"
ansible-playbook -i "$INV" playbooks/cloud.yml -e "cloud_oidc_file=$OIDC"
~~~

첫 명령은 SSH와 AWS 호출 없이 입력만 검사한다. 두 번째 명령은 새 클라우드에 [kubeadm 설정](../../srcs/ansible/roles/cloud_oidc/templates/kubeadm.yml.j2)을 적용한다. 기존 클러스터의 발급자·JWKS 주소·API 대상이 다르면 자동 변경이나 초기화 없이 중단한다. 기존 VM과 하이브리드에는 이 파일이 필요 없다.

### 1.2 공개키 게시와 회수

[OIDC 플레이북](../../srcs/ansible/playbooks/cloud-oidc.yml)은 기본 실행 시 노드 5대의 kubelet 인증과 Ready, 현재 발급자와 서명키, 내부 API용 토큰 인증과 STS 전용 토큰의 API 접근 거부를 검사한다. 토큰은 컨트롤 플레인에서만 사용한다. `cloud.yml`도 이 검사를 수행한다. 게시와 회수는 명시한 경우에만 관리 PC에서 실행한다.

~~~bash
oidc=(ansible-playbook -i "$INV" playbooks/cloud-oidc.yml -e "cloud_oidc_file=$OIDC")
"${oidc[@]}" -e cloud_oidc_action=publish
"${oidc[@]}" -e cloud_oidc_action=verify
~~~

- 관리 PC에는 조건부 쓰기·삭제를 지원하는 AWS CLI v2와 승인된 프로필이 필요하다. 계정과 CloudFront 배포·OAC 원본을 확인한다. 대상 버킷에서 두 객체 조회, 부재 확인, 조건부 생성 및 JWKS 삭제 권한이 필요하다. 업무 Pod에는 게시 권한을 주지 않는다.
- JWKS와 Discovery 순서로 없는 객체만 생성한다. 기존 내용이 다르면 덮어쓰지 않는다. 게시 후 CloudFront의 두 문서가 현재 클러스터와 일치해야 성공한다. `verify`는 S3 변경 없이 공개 경로를 재확인한다.
- 최초 게시 후 #430에서 `bash infra.sh verify-oidc`와 IAM 설정을 진행한다. 이후 서비스별 ServiceAccount·projected token과 실제 STS 역할 및 권한을 별도로 검증한다.
- 같은 발급자에 두 시험 클러스터를 동시에 연결하지 않는다. 교체 전 업무와 백업, CSI·PVC 정리를 마치고 기존 노드가 Ready일 때 아래 명령을 실행한다. 현재 JWKS만 조건부로 삭제하고 공개 경로의 차단을 확인한다. Discovery와 IAM 리소스는 유지한다. 이전에 발급된 STS 세션은 남을 수 있으므로 새 세션 발급 거부를 별도로 확인한다.

~~~bash
"${oidc[@]}" -e cloud_oidc_action=withdraw
~~~

### 1.3 서비스 IAM Role과 ServiceAccount 연결

1.2절의 공개키를 게시한 뒤 #430에서 OIDC 확인과 IAM 적용을 마친다. #430은 IAM Provider·Role·신뢰 정책을 관리한다. [cloud-identity.yml](../../srcs/ansible/playbooks/cloud-identity.yml)은 네이티브 클라우드에서만 별도로 실행한다. `cloud.yml`에는 포함되지 않는다.

관리 PC의 Ansible Python에 PyYAML이 필요하다. 같은 환경의 전체 인벤토리와 1.1절의 OIDC JSON을 재사용한다. `IDENTITY`는 #430의 `bash infra.sh output --mode identity`가 출력한 공개 JSON, `RENDER`는 같은 선택으로 생성한 최신 `generated/cloud-*` 디렉터리의 절대 경로다. 상태 파일·AWS 키·Vault를 넘기지 않는다.

~~~bash
: "${INV:?}" "${OIDC:?}" "${IDENTITY:?}" "${RENDER:?}"
identity=(ansible-playbook -i "$INV" playbooks/cloud-identity.yml
          -e "cloud_oidc_file=$OIDC" -e "cloud_identity_file=$IDENTITY" -e "cloud_identity_dir=$RENDER")
"${identity[@]}" --tags contract
"${identity[@]}" --tags preflight
"${identity[@]}"
"${identity[@]}" --tags verify
~~~

| 단계 | 수행 내용 |
|---|---|
| `contract` | 원격 접속 없이 계정·버킷·issuer·Provider·Role과 [서비스 계정 목록](../../srcs/ansible/roles/cloud_identity/files/binding.py)을 대조한다. [워크로드 검사](../../srcs/ansible/roles/cloud_identity/files/workloads.py)는 Pod, Spark, Airflow 작업 설정, 선택한 CSI 패치의 STS 대상·토큰 경로·마운트와 환경변수를 확인한다. |
| `preflight` | 노드 인증과 현재 클러스터의 공개키를 CloudFront에서 재확인하고 기존 객체의 소유권과 설정 충돌을 검사한다. 지속되는 Kubernetes 객체를 변경하지 않는다. |
| 기본 실행 | 위 검사 후 누락된 업무 ServiceAccount와 선택된 Spark Driver의 권한만 생성하고 다시 읽는다. 기존 객체가 다르면 중단한다. 목록에서 제외된 계정이나 권한은 자동 삭제하지 않는다. |
| `verify` | 컨트롤 플레인에서 업무 계정별 10분짜리 STS 전용 토큰을 받아 서울 리전의 [AssumeRoleWithWebIdentity](https://docs.aws.amazon.com/STS/latest/APIReference/API_AssumeRoleWithWebIdentity.html)를 호출한다. 반환된 Role ARN, 주체, 대상이 일치해야 한다. 15분 세션의 인증 정보와 토큰은 저장하거나 출력하지 않는다. |

Spark Driver와 Executor 계정은 `delta-loader`와 `spark-decision`에만 사용한다. Driver와 Executor는 서비스별 AWS Role을 공유한다. Kubernetes Pod 관리 Role은 Driver만 받는다. Spark를 선택하면 클러스터 범위의 ValidatingAdmissionPolicy와 Binding을 함께 만든다. 적용 조건은 `default`의 지정된 두 Driver 사용자가 Pod를 생성하거나 수정하는 요청이다. 각 Driver는 자기 서비스의 Executor 계정만 지정할 수 있다. Python Live Decision은 S3 권한이나 전용 IAM·Executor 계정을 사용하지 않는다.

실제 Pod에는 #430에서 생성한 `serviceAccountName`, 읽기 전용 [projected token](https://kubernetes.io/docs/concepts/storage/projected-volumes/), `AWS_ROLE_ARN`과 `AWS_WEB_IDENTITY_TOKEN_FILE`이 함께 들어가야 한다. 이 단계에서는 앱과 데이터 작업을 시작하지 않는다. 이후 서비스별로 승인된 매니페스트를 배포하고 실제 Pod의 STS 호출자와 S3 허용·거부 경로를 확인한다.

CSI만 선택하면 `service-accounts.yaml`은 없어도 된다. 1.4절에서 `kube-system/ebs-csi-controller-sa`를 드라이버와 함께 생성한다. 이후 `"${identity[@]}" --tags verify-csi`로 컨트롤러 설정과 해당 계정의 STS 교환만 다시 확인할 수 있다.

### 1.4 네이티브 클라우드 EBS CSI Driver

#430의 IAM과 렌더에 `ebs-csi-controller`가 포함되어야 한다. 1.3절과 같은 입력을 사용해 모니터링이나 PVC 배포 전에 [cloud-ebs-csi.yml](../../srcs/ansible/playbooks/cloud-ebs-csi.yml)을 별도로 실행한다. `cloud.yml`과 VM·하이브리드에서는 자동으로 실행되지 않는다.

~~~bash
: "${INV:?}" "${OIDC:?}" "${IDENTITY:?}" "${RENDER:?}"
ebs=(ansible-playbook -i "$INV" playbooks/cloud-ebs-csi.yml
     -e "cloud_oidc_file=$OIDC" -e "cloud_identity_file=$IDENTITY" -e "cloud_identity_dir=$RENDER")
"${ebs[@]}" --tags preflight
"${ebs[@]}"
"${ebs[@]}" --tags verify
~~~

- 관리 PC에서 [공식 차트 2.70.0](https://github.com/kubernetes-sigs/aws-ebs-csi-driver/releases/tag/helm-chart-aws-ebs-csi-driver-2.70.0)을 내려받아 SHA-256을 확인한다. PATH에 Helm이 없는 Linux amd64 호스트는 [Helm 4.3.3](https://github.com/helm/helm/releases/tag/v4.3.3)도 임시 디렉터리에서 같은 방식으로 검증해 사용한다. 인터넷 없이 입력만 확인하려면 Helm과 kubectl, PyYAML을 준비하고 `"${ebs[@]}" --tags contract -e "cloud_ebs_chart=$CHART"`를 실행한다. `CHART`는 공식 `aws-ebs-csi-driver-2.70.0.tgz`의 절대 경로다.
- [렌더러](../../srcs/ansible/roles/cloud_ebs_csi/files/ebs_render.py)는 `helm template` 결과에 #430의 `patches/ebs-csi-controller.patch.yaml`을 로컬 병합한다. 컨트롤러는 서울 리전과 Web Identity를 사용한다. 정적 AWS 키를 주입하지 않는다. [공식 설치 가이드](https://github.com/kubernetes-sigs/aws-ebs-csi-driver/blob/v1.70.0/docs/install.md)에 따라 IMDSv2 홉 제한 1을 유지하고 워커의 노드 플러그인에만 호스트 네트워크를 설정한다.
- `preflight`는 OIDC 공개키와 노드 상태, 워커 4대의 EC2 계정·리전·사설 IP와 동일 VPC 여부를 확인하고 서버 측 차이를 검사한다. `pending`이면 설치 또는 변경이 필요하다. 기존 Helm 릴리스 등 다른 관리자가 만든 동명 리소스가 있으면 중단한다.
- 기본 실행은 차이가 있을 때만 `team5-cloud-ebs-csi` 관리자로 서버 측 적용한다. 재실행할 때도 같은 플레이북을 사용한다. [설치 확인](../../srcs/ansible/roles/cloud_ebs_csi/files/ebs_cluster.py)은 컨트롤러와 노드 플러그인 준비 상태, 워커별 CSINode의 인스턴스 ID와 가용 영역, 컨트롤러 계정의 STS 교환을 검사한다. `verify`는 변경을 적용하지 않고 검사만 수행한다.

이 단계에서 StorageClass·PVC·PV를 만들지 않는다. 이미 대기 중인 EBS PVC가 있으면 드라이버 가동 시 볼륨이 생성되어 과금될 수 있다. 신규 환경의 실제 프로비저닝과 마운트는 4절에서 확인한다.

### 1.5 업무용 NFS 공유 스토리지

클라우드 기반 구축 후 Airflow·Spark·마감·복구 작업을 배포하기 전에 [cloud-storage.yml](../../srcs/ansible/playbooks/cloud-storage.yml)을 별도로 실행한다. #430의 최신 전체 인벤토리를 사용한다. 보안 그룹에서 워커 4대가 `k8s-01`의 사설 TCP 2049로 연결할 수 있도록 송수신을 허용한다. VM·하이브리드 플레이북에서는 실행하지 않는다.

~~~bash
storage=(ansible-playbook -i "${INV:?cloud hosts.generated.json 필요}" playbooks/cloud-storage.yml)
"${storage[@]}" --tags contract
"${storage[@]}" --tags preflight
"${storage[@]}"
"${storage[@]}" --tags verify
~~~

| default PVC | k8s-01 공유 경로 | 컨테이너 경로 | UID:GID | 선언 용량 |
|---|---|---|---|---|
| `airflow-shared` | `/srv/nfs/airflow-shared` | `/opt/airflow/shared` | 1000:1000 | 10Gi |
| `delta-state` | `/srv/nfs/delta-state` | `/state` | 185:0 | 9Gi |

- `contract`는 원격 접속 없이 대상과 [공유 설정](../../srcs/ansible/roles/cloud_storage/files/storage.py)을 확인한다. `preflight`는 Kubernetes 노드, 기존 PV·PVC, 루트 디스크 경로와 NFS 설정을 조회하고 생성할 객체를 서버 측에서 사전 검사한다.
- 기본 실행은 네 워커에 NFS 클라이언트를 설치하고 `k8s-01`에서만 NFS 서버를 활성화한다. 기존 루트 EBS에 필요한 디렉터리만 준비한다. 디스크 포맷, 추가 볼륨 생성, 기존 데이터 복사와 재귀 권한 변경은 하지 않는다.
- 워커별 NFSv4.1 연결과 앱 UID 간 파일 공유를 확인하고 정적 PV·PVC 두 쌍을 생성한다. `ReadWriteMany`, `storageClassName: ""`, `Retain`을 사용하며 1.4절의 EBS CSI 설치와 독립적이다. 같은 이름의 타 소유 객체, 다른 서버 주소, 다른 디스크 또는 권한 충돌이 있으면 중단한다.
- `verify`는 두 쌍의 Bound 상태와 활성 내보내기를 검사하고, 기본 실행과 같이 각 워커에 임시 마운트해 두 공유 경로의 시험 파일을 순서대로 읽고 쓴 뒤 정리한다. 배포 전 실행별 입력 파일과 복구 자료는 별도로 준비한다.

두 PVC의 선언 용량은 예약 공간이나 사용 한도가 아니다. OS·컨테이너·로그와 공유하는 루트 파일시스템의 여유 공간을 확인한다. `k8s-01`이 중단되면 두 공유 경로 모두 영향을 받는다. `Retain` 정책도 Terraform의 EC2 삭제에 따른 루트 EBS 삭제를 막지 못하므로 종료 전 필요한 데이터를 내보낸다.

## 2. AWS 프론트와 독립 Envoy

선행 조건은 앱 네임스페이스, team5-dockerhub, frontend-env, recommendation-token, DB 마이그레이션, 백엔드 서비스 및 승인된 이미지다. #430 기본 네임스페이스는 default다. 다른 네임스페이스는 프론트 내부 백엔드 DNS 등 종속 설정도 일치하는 경우에만 cloud_namespace로 지정한다.

~~~bash
ansible-playbook -i "$INV" playbooks/cloud-frontend.yml -e "cloud_frontend_file=$FRONT"
ansible-playbook -i "$INV" playbooks/cloud-frontend.yml --tags verify -e "cloud_frontend_file=$FRONT"
~~~

첫 명령은 #430 프론트와 [독립 Envoy](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/kustomization.yaml)를 같은 네임스페이스에 적용하고 검증한다. 두 번째는 재적용 없이 상태를 확인한다. 프론트 내부 Django → 백엔드용 Envoy는 유지한다. 별도 Cloudflared 및 AWS LoadBalancer Service는 생성하지 않는다.

- NLB → frontend-nodeport(TCP 30080, Local) → app=frontend-envoy(8080) → frontend-headless:8080 → 프론트로 연결한다. Envoy 관리 포트 9901은 Pod 로컬에서만 수신한다.
- [설정](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/envoy.yaml)은 Host와 CloudFront-Forwarded-Proto를 재작성하지 않는다. 추천 GET의 1회 재시도와 지정 POST의 연결 실패 시에만 1회 재시도, LEAST_REQUEST를 유지한다. 업스트림 상태는 /static/storefront.css의 HTTP 200으로 판정한다.
- [Deployment](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/deployment.yaml)는 서로 다른 워커에 2개를 배치한다. 무중단 롤링 업데이트 시 새 Pod용 세 번째 워커 여유가 필요하다. 준비 검사는 Envoy /ready와 프론트 CSS를 모두 확인한다. 설정 변경은 ConfigMap 해시로 반영된다.
- Ansible은 rollout과 서로 다른 워커 2대 이상의 Ready EndpointSlice를 확인하고 해당 워커에서 자신의 사설 IP:30080으로 CSS 200을 확인한다. 모든 워커가 NLB Healthy일 필요는 없다. 이 검사는 AWS 보안 그룹과 외부 접속을 증명하지 않는다.

## 3. 장애 전환 시험

이 독립 Envoy는 Ansible의 `cloud_frontend` 역할 폴더에서 관리한다. Jenkins 변경 감지기는 이 경로를 Ansible 검사 대상으로 분류한다. 아래 Docker 시험은 별도로 실행한다.

로컬 Docker, Python 3, PyYAML, kubectl, 로컬 python:3.12-slim과 envoyproxy/envoy:v1.40.2 이미지가 필요하다. 배포 이미지와 동일한 다이제스트를 시험하려면 로컬 이미지를 ENVOY_TEST_IMAGE에 지정한다.

~~~bash
python3 -B roles/cloud_frontend/files/frontend-envoy/test_proxy.py
~~~

[격리 시험](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/test_proxy.py)은 외부 포트 공개 없이 모의 프론트 2개와 실제 프록시 2개를 실행한다. 프론트 한 대 중단 후 남은 대상으로 수렴하는지, 다른 프록시가 응답하는지, 모든 프론트 중단 시 준비 검사가 실패하는지, 재기동 후 복구되는지 확인한다. 두 프록시 사이의 전환은 클라이언트가 직접 수행한다.

AWS 시험에서는 NLB 대상 상태를 Ready Envoy 워커 목록과 대조한다. 승인된 시험 시간에 한 Pod 교체 전후로 캐시되지 않는 CloudFront 요청을 반복해 실패 수, 신규 연결 회복 시각과 대상 복귀를 기록한다. 정적 CSS는 CloudFront 캐시로 응답할 수 있으므로 외부 장애 전환의 단독 증거로 사용하지 않는다. 배포 명령은 장애를 강제로 유발하지 않는다.

## 4. 네이티브 클라우드 서버 모니터링

[cloud-monitoring.yml](../../srcs/ansible/playbooks/cloud-monitoring.yml)은 별도로 실행한다. `cloud.yml`만 실행하면 모니터링은 설치되지 않는다. [하이브리드](hybrid.md)의 터널이나 온프레미스 Prometheus를 사용하지 않는다.

| 대상 | 수집 방식 |
|---|---|
| 컨트롤 플레인 1대, 워커 4대 | `service=kubernetes-nodes` |
| PostgreSQL 3대 | `service=postgresql`. 단일 Redis를 함께 사용하는 postgresql-01도 한 번만 등록 |
| Kafka 3대 | `service=kafka` |

클라우드 워커에 배치한 Prometheus가 인벤토리의 11개 사설 IPv4 주소에서 `job=aws-vm`, `environment=cloud`로 CPU·메모리·루트 디스크를 수집한다. 배스천은 이 인벤토리에 없다. 서비스별 지표, 애플리케이션 로그 및 HPA용 Metrics Server는 별도 범위다.

### 4.1. 배포 전 준비

- #430의 cloud 인벤토리와 **같은 환경**의 `prometheus-storage.yaml`만 전달한다. [로컬 렌더러](../../srcs/ansible/roles/cloud_monitoring/files/render.py)는 암호화한 cloud-gp3 StorageClass와 prometheus-data 5Gi PVC를 검사한다. [기존 Grafana](../../srcs/kubernetes/grafana/components.yaml)의 grafana-data 1Gi PVC도 같은 클래스를 사용한다. 새 환경에 실제 배포하면 gp3 볼륨 2개, 총 6Gi가 생성될 수 있다. `WaitForFirstConsumer`이므로 파드 배치 후 바인딩을 확인한다.
- #430의 네트워크에서 워커 보안 그룹 → 컨트롤 플레인·워커·PostgreSQL·Kafka 보안 그룹의 사설 TCP 9100 송수신을 허용한다. 인터넷에는 공개하지 않는다. 주소가 바뀌면 새 인벤토리로 다시 실행한다.
- 1.4절의 설치 및 검증을 마치고 5.2절에서 생성한 `kube-system/grafana-admin`의 `admin-password` 키를 준비한다.
- 관리 PC에서 1절의 `ANSIBLE_CONFIG`와 `INV`를 설정한다. Ansible의 Python 환경에 PyYAML이 필요하다. 컨트롤 플레인은 `kubectl`, `diff`, `/etc/kubernetes/admin.conf`를 사용한다.

### 4.2. 설치와 점검

~~~bash
: "${STORAGE:?검토한 prometheus-storage.yaml 절대 경로 필요}"
MON=(-i "$INV" playbooks/cloud-monitoring.yml -e "cloud_prometheus_storage_file=$STORAGE")
ansible-playbook "${MON[@]}" --tags contract
ansible-playbook "${MON[@]}" --tags preflight
ansible-playbook "${MON[@]}"
ansible-playbook "${MON[@]}" --tags verify
~~~

첫 명령은 관리 PC에서만 입력과 렌더링을 확인한다. 두 번째는 실제 클러스터에서 [노드·Secret·스토리지·기존 소유권과 적용 차이](../../srcs/ansible/roles/cloud_monitoring/tasks/preflight.yml)를 검사한다. 같은 이름의 기존 리소스가 이 역할의 관리 대상이 아니면 중단한다. 선행 검사만으로 보안 그룹 통신과 볼륨 생성 권한을 증명할 수 없다.

세 번째는 [수집기](../../srcs/ansible/roles/aws_node_exporter/tasks/main.yml)를 설치하고 배포 차이가 있을 때만 서버 측 적용을 수행한다. 기존 VM의 수집 작업, 알림 규칙, Discord 설정을 복사하지 않는다. 네 번째는 재적용 없이 [파드·PVC·Grafana DB와 11대의 지표 및 라벨](../../srcs/ansible/roles/cloud_monitoring/tasks/verify.yml)을 확인한다. `--limit`으로 일부 서버만 적용하지 않는다.

Grafana와 Prometheus는 ClusterIP로만 노출한다. 클러스터에 접근 가능한 관리 PC에서 해당 cloud 컨텍스트를 확인한 뒤 `kubectl -n kube-system port-forward svc/grafana 3000:3000`을 실행하고 로컬 3000번 포트로 접속한다. AWS 카드에서 서버를 선택해 CPU·메모리·루트 디스크를 확인한다. CPU의 5분 평균은 기동 직후 표본이 부족할 수 있다.

관리 PC에서 `python3 -B roles/cloud_monitoring/files/test_render.py`로 렌더링과 비정상 입력을 검사할 수 있다. 실제 AWS에서의 최종 확인은 위의 설치와 검증 명령으로 진행한다.

## 5. 클라우드 PostgreSQL 앱 DB와 pgvector

신규 AWS 환경에서 `cloud.yml`로 PostgreSQL 18과 Patroni를 구성한 뒤 [cloud-postgresql-apps.yml](../../srcs/ansible/playbooks/cloud-postgresql-apps.yml)을 별도로 실행한다. 기존 VM과 하이브리드의 실행 경로에는 연결하지 않았다. 운영 데이터, 시험 DB와 시험 계정은 이관하지 않는다.

| DB | 소유자 | 준비 범위 |
|---|---|---|
| `team5_shop` | `team5_shop` (로그인 불가) | `public.vector` 0.8.7, rec·catalog·conversion 기본 테이블, rec_web 소유의 web 스키마 |
| `airflow` | `airflow_svc` | 메타데이터용 빈 DB |
| `mlflow` | `mlflow` | 모델 추적용 빈 DB |

[권한 설계](../../../docs/DB_설계.md)와 VM 카탈로그에 맞춰 로그인 계정 7개를 분리한다. `rec_api`는 추천·상품 이력 조회와 전환 예측 기록, `rec_writer`는 추천 관계 적재, `rec_catalog_writer`는 상품 이력·검색 데이터 적재, `rec_web`은 웹 스키마 관리, `rec_pipeline_reader`는 전환 예측 조회에 사용한다. 나머지 두 계정은 위의 메타데이터 DB 소유자다. `rec_relation_loader`와 `rec_relation_reader`는 로그인 불가 역할이다. `trial279`, `mlflow279`, `t279_*`는 생성·수정 대상에서 제외한다.

### 5.1. 실행

1. 1절의 `INV`와 `ANSIBLE_CONFIG`를 설정한다. Git 외부의 Ansible Vault 암호화 파일에 `cloud_db_passwords` 매핑을 만든다. 키는 위의 로그인 계정 7개만 사용한다. 앱에 전달할 자격 증명과 일치시킨다. 기존 계정의 비밀번호는 재실행해도 변경되지 않는다.
2. 아래 순서로 입력, 서버 상태, 적용 결과를 확인한다. `--limit`으로 일부 노드만 실행하지 않는다.

~~~bash
: "${VAULT:?앱 계정용 Ansible Vault 파일 경로 필요}"
DB=(-i "$INV" playbooks/cloud-postgresql-apps.yml)
ansible-playbook "${DB[@]}" --tags contract -e "@$VAULT" --ask-vault-pass
ansible-playbook "${DB[@]}" --tags preflight
ansible-playbook "${DB[@]}" -e "@$VAULT" --ask-vault-pass
ansible-playbook "${DB[@]}" --tags verify
~~~

- `contract`는 관리 PC에서만 인벤토리·SQL 경로·입력 키를 검사한다. `preflight`는 각 DB의 로컬 소켓으로 클러스터 식별자와 주 서버 1대·복제본 2대의 스트리밍 상태를 확인하고 패키지 설치 계획을 점검한다.
- [패키지 준비](../../srcs/ansible/roles/cloud_postgresql_apps/tasks/package.yml)는 VM과 동일한 `postgresql-18-pgvector=0.8.7-1.pgdg24.04+1`을 사용한다. 이미 같은 버전이면 설치를 건너뛰고 다른 버전이면 중단한다. APT 목록에 해당 빌드가 없으면 Ubuntu Noble amd64용 PGDG 보관 패키지를 내려받아 서명된 색인에서 확인한 SHA-256과 대조한다. `--tags preflight`에서도 이 파일을 APT 캐시에 저장할 수 있다. 모의 설치에서 다른 패키지 변경이 필요하면 중단한다. 설치 후 세 노드의 패키지와 확장 버전을 다시 확인한다.
- [초기화 코드](../../srcs/ansible/roles/cloud_postgresql_apps/files/bootstrap.py)는 Patroni의 Python과 psycopg2로 주 서버를 다시 확인하고 실행한다. 비밀번호는 표준 입력으로만 전달한다. 기존 DB나 역할에 이 도구의 관리 표시가 없으면 중단한다. DB 생성은 트랜잭션 밖에서 실행되므로 중단된 경우 소유자와 관리 표시를 확인한다. 기존 DB를 자동 삭제하거나 인수하지 않는다.
- [추천](../../../ml/rec_model/sql/postgres.sql), [상품 이력](../../../data-pipeline/data08/catalog.sql), [구매 전환](../../../web/recommendation_api/sql/conversion_predictions.sql), [상품 검색](../../../data-pipeline/data08/init_product_search.sql) SQL을 최초 한 번 적용한다. 검색 테이블 두 개는 적재 계정에 조회·삽입만 허용한다. `verify`는 DB 3대에서 계정·소유자, 주요 권한과 벡터 연산을 확인한다.
- Django 테이블은 상단의 쇼핑몰 초기화 절차로 생성한다. Airflow·MLflow 마이그레이션, 데이터 적재와 앱 로그인은 별도로 확인한다. 이 플레이북은 pg_hba, HAProxy, Redis, 재생 시계 및 기존 시험 파드를 변경하지 않는다.

### 5.2. 앱과 모니터링용 Kubernetes Secret 9개

신규·기존 클라우드 모두 5.1절을 먼저 실행한다. `rec_writer`는 [관계 적재](../../../ml/rec_model/load_postgres_relations.py) 중 버전 행을 잠그고 성공 또는 실패를 기록한다. 앱 DB 초기화는 `rec.recommendation_relation_version`의 `state`, `source_sha256`, `expected_rows`, `train_cutoff_at`에 필요한 UPDATE 권한을 보완한다.

클라우드 [전용 플레이북](../../srcs/ansible/playbooks/cloud-app-config.yml)은 2차 통합 실행에 포함된다. 앱과 모니터링 배포 전에 다음 입력을 준비한다. 값은 Git 외부의 암호화된 Vault에서 읽으며 플레이북이 비밀번호를 임의로 생성하거나 DB·Redis 계정 비밀번호를 변경하지 않는다.

- `cloud_db_passwords`는 5.1절의 매핑을 그대로 쓴다. 앱에 필요한 로그인 5개만 사용한다. `redis_password`는 1절에서 단일 Redis에 설정한 값과 같아야 한다.
- `cloud_app_secrets` 매핑에는 아래 표의 세 번째 열에 있는 9개 키만 문자열로 지정한다. Docker Hub는 비공개 이미지를 읽을 수 있는 읽기 전용 사용자와 토큰을 사용한다. `recommendation_token`에는 공백 없는 출력 가능한 ASCII를 사용한다.
- Airflow Fernet 키는 무작위 32바이트를 URL-safe Base64로 인코딩한 값이다. 기존 메타데이터 DB를 복원한다면 해당 DB에 사용했던 키를 유지한다. JWT와 API에는 서로 다른 난수를 사용한다.

| 네임스페이스 | Secret | `cloud_app_secrets` 입력 | 사용처 및 기존 계정 |
|---|---|---|---|
| default | `team5-dockerhub` | `dockerhub_username`, `dockerhub_read_token` | Docker Hub용 `.dockerconfigjson` |
| default | `frontend-env` | `django_secret_key` | `rec_web` 계정, 단일 Redis DB 0과 Kafka 브로커 3대 |
| default | `backend-env` | 없음 | `rec_api` 계정, 동일한 Redis·Kafka와 모델 경로 `models/retraining/rec_model/current.json` |
| default | `recommendation-token` | `recommendation_token` | 웹·API·구매 전환 워커·학습 작업의 공통 인증 |
| default | `mlflow-env` | 없음 | `mlflow` DB의 `mlflow` 계정으로 `MLFLOW_BACKEND_STORE_URI`만 구성 |
| default | `airflow-metadata` | `airflow_fernet_key`, `airflow_jwt_secret`, `airflow_api_secret_key` | `airflow` DB의 `airflow_svc` 계정 |
| default | `airflow-login` | `airflow_admin_password` | `passwords.json`의 admin 항목 |
| default | `airflow-model-db` | 없음 | `team5_shop` DB의 `rec_writer` 계정으로 `REC_POSTGRES_DSN`만 구성 |
| kube-system | `grafana-admin` | `grafana_admin_password` | `admin-password` 키 |

[생성 코드](../../srcs/ansible/roles/cloud_secrets/files/cloud_app_config.py)는 HAProxy 3대의 사설 주소와 쓰기 포트 `haproxy_rw_port`(기본 5000)를 사용한다. Redis 주소는 `redis_servers`의 단일 노드, Kafka 주소는 `kafka` 그룹의 9092 포트에서 가져온다. 허용 호스트와 S3 설정은 #430의 `cloud-viewer`와 `backend-runtime` ConfigMap을 사용하고 S3 인증은 IAM을 사용한다. VM용 RustFS·SSH·AWS 접근 키는 복사하지 않는다.

~~~bash
: "${INV:?cloud 인벤토리 필요}" "${VAULT:?DB·Redis·앱 입력을 포함한 Vault 경로 필요}"
SECRETS=(-i "$INV" playbooks/cloud-app-config.yml -e "@$VAULT" --ask-vault-pass)
ansible-playbook "${SECRETS[@]}" --tags contract &&
ansible-playbook "${SECRETS[@]}" --tags preflight &&
ansible-playbook "${SECRETS[@]}" &&
ansible-playbook "${SECRETS[@]}" --tags verify
~~~

- `contract`는 관리 PC에서만 인벤토리와 입력을 검사한다. `preflight`는 추가로 클러스터의 소유권·유형·키 구성을 확인한다. 관리 라벨이 없거나 다른 컨트롤러가 소유하는 Secret, 예상과 다른 키가 있는 Secret은 덮어쓰지 않는다.
- 적용 시 9개 모두 먼저 검사하고 필요한 객체만 생성·갱신한다. 중간에 API 오류가 발생하면 앞선 변경은 남을 수 있다. 원인을 해결하고 같은 입력으로 다시 실행한다. `verify`는 쓰기 없이 9개 객체의 저장 값까지 대조한다. 오류를 조사할 때도 비밀값을 출력하지 않는다.
- 이후 #430의 클라우드 배포 설정을 사용한다. 기존 GitOps VM용 매니페스트에는 별도의 정적 인증 참조가 있다. Secret 갱신은 기존 파드를 재시작하지 않는다. 환경 변수나 초기화 시 읽는 값을 변경했다면 해당 앱 배포에서 반영을 확인한다.
- Airflow는 `common_model_retraining`의 `rec_model.relations` 작업 파드에서만 `airflow-model-db`를 필수 `secretKeyRef`로 읽는다. 정상 입력으로 작업 성공, 해당 버전의 `state = 'ready'`, `expected_rows`와 `rec.item_neighbor`의 버전별 행 수 일치를 확인한다. 일 마감 DAG의 VM SSH와 Discord 의존성은 이 9개에 포함되지 않는다.

## 6. 클라우드 Kafka 업무용 토픽

1절에서 Kafka 4.4.0 브로커 3대를 준비한 뒤 **프로듀서와 컨슈머를 시작하기 전에** [전용 플레이북](../../srcs/ansible/playbooks/cloud-kafka-topics.yml)을 별도로 실행한다. 기존 VM 및 하이브리드 설치 경로에서는 호출하지 않는다. VM 메시지, 소비자 오프셋, 시험 및 백업 토픽을 복사하지 않는다.

| 토픽 | 파티션 | 별도 설정 |
|---|---:|---|
| `rec_behavior` | 6 | zstd |
| `rec_behavior_clean` | 6 | zstd, 30일 보관 |
| `rec_behavior_live`, `rec_behavior_live_clean` | 각각 6 | LogAppendTime |
| `live-judge-<RUN_ID>` | 1 | compact, 복제 3, 최소 ISR 2. 최신 렌더 디렉터리 지정 시 생성 |
| `rec_conversion_request` | 6 | 7일 보관 |
| `rec_conversion_request_failed` | 6 | 브로커 기본값 사용 |
| `rec_feedback` | 3 | 브로커 기본값 사용 |
| 선택 사항인 `<실행 ID>-replay-progress` | 1 | compact, retention.ms=-1 |

[업무 토픽](../../srcs/ansible/roles/cloud_kafka_topics/files/topics.py)은 복제 계수 3, 최소 동기 복제본 2를 사용한다. 상태 토픽 외에는 LogAppendTime을 지정한다. 재생 진행 토픽을 사용하는 경우에만 아래 배열에 `-e "cloud_kafka_replay_run_id=$RUN_ID"`를 추가한다. 재생 ID는 소문자·숫자 묶음을 하이픈으로 연결하며 최대 길이는 233자다. 실제 재생 작업의 DATA06_REPLAY_PROGRESS_TOPIC과 생성될 이름을 대조한다. 토픽만 준비할 때도 실시간 상태 토픽이 필요하면 `-e "cloud_identity_dir=$RENDER"`를 추가한다.

### 실시간 Redis DB 1 최초 준비

`cloud-setup.yml`은 판정기 이후 [실시간 소비자](../../srcs/ansible/playbooks/cloud-live-redis-consumer.yml)를 실행한다. 웹 발행을 열기 전에 토픽이 비어 있고 기존 소비자와 그룹이 없는지 확인한다. 최초 기동 Job은 기존 소비자 이미지와 `frontend-env`의 `REDIS_URL` 참조를 사용하며 DB 1만 선택한다. Redis가 비어 있을 때만 원자적으로 `rec:redis:recovered`를 생성한다. 중간에 배포가 실패해 유효한 표시만 남았다면 그대로 재사용한다.

기존 소비자는 기동 상태와 DB 1 표시를 읽기 전용으로 검사한다. 신규 기동 시 데이터가 이미 있거나 Redis 재시작으로 표시가 무효인 경우 자동 복구하지 않는다. `kubectl -n default get jobs`에서 `cloud-db1-ready-` 작업을 확인하고 기존 스냅샷과 소비 위치를 대조한 뒤 복구 절차를 따른다. DB 0을 초기화하거나 기존 표시를 삭제하지 않는다.

### Python Live Decision

최신 #430의 `live-decision.yaml`을 사용한다. 최종 `RUN_ID`는 Terraform의 `CLOUD_LIVE_RUN_ID` 지정값이며, 미지정 시 `identity_scope.run`을 사용한다.

**Backend 배포 전 수동 설정** — Terraform이 배포 파일을 생성할 때마다 `$RENDER/backend.yaml`의 `backend-runtime-*` ConfigMap에서 `REC_FALLBACK_LIVE_RUN_ID`를 `CLOUD_LIVE_RUN_ID`와 같은 값으로 직접 설정한다. 미지정 시에는 `live-decision.yaml`의 최종 `RUN_ID`를 사용한다. Airflow 재생용 `REPLAY_RUN_ID`는 변경하지 않는다.

배포 전에 이벤트 발행자, Backend, 판정기, 실시간 Redis 소비자의 실행 ID가 모두 일치하고 소비자가 `isolation.level=read_committed`를 사용하는지 확인한다. 응용 서비스의 입력은 기동 완료 전까지 중지한다.

~~~bash
live=(ansible-playbook -i "$INV" playbooks/cloud-live-decision.yml -e "cloud_identity_dir=$RENDER")
"${live[@]}" --tags contract
# cloud-setup.yml에 포함되어 있다. 개별 기동 시에는 team5-dockerhub Secret이 필요하다.
"${live[@]}"
# 실제 이벤트가 처리된 뒤에만 실행한다.
"${live[@]}" --tags verify
~~~

최초 생성은 입력·출력·상태 토픽의 모든 끝 오프셋이 0이고 기존 Live Spark Deployment·ReplicaSet과 Driver·Executor Pod가 정지한 상태에서만 진행한다. 기존 데이터가 있거나 다른 배포가 관리 중이라면 입력을 멈춘 채 GitOps `apps/live-decision/README.md`의 인계 절차를 따른다. 자동으로 오프셋을 초기화하거나 기존 판정기를 삭제하지 않는다. 동시 배포를 피하고 이전 Spark 자동 동기화도 중지한다.

승인된 `data06-sha-1ad9384`의 digest와 Kafka 주소 3개, Recreate 1개를 확인한다. 재실행은 같은 관리 대상의 기동 상태를 확인한다. 기본 실행은 현재 Pod의 `LIVE_READY`를 기다린다. `verify`는 리소스를 생성하지 않고 그 뒤의 `LIVE_COMMITTED`까지 확인한다. 입력이 없으면 검증이 실패할 수 있다.

~~~bash
TOPICS=(-i "${INV:?cloud hosts.generated.json 필요}" playbooks/cloud-kafka-topics.yml)
ansible-playbook "${TOPICS[@]}" --tags contract
ansible-playbook "${TOPICS[@]}" --tags preflight
ansible-playbook "${TOPICS[@]}"
ansible-playbook "${TOPICS[@]}" --tags verify
~~~

`contract`는 관리 PC에서만 인벤토리를 검사한다. `preflight`와 `--check`는 KRaft ID, 브로커 주소·ID 및 기존 대상 토픽을 조회하고 누락 목록을 출력한다. 일반 실행은 누락분만 생성하고 `verify`는 누락 시 실패한다. 설정 불일치나 리더·동기 복제본 이상이 있으면 기존 토픽을 변경하거나 삭제하지 않고 중단한다. 생성 도중 실패하면 원인을 확인하고 사전 점검부터 다시 실행한다.

## 7. 선호 Primary 자동 복귀와 백업

`cloud.yml`과 `cloud-pg-failback.yml`은 [자동 복귀 역할](../../srcs/ansible/roles/cloud_pg_failback/tasks/main.yml)을 기본 활성화한다. VM·하이브리드에서는 설치하지 않는다. 신규 클라우드는 Redis 호스트에서 먼저 DB를 기동한다. 장애 승급은 기존 Patroni 정책에 맡긴다. Redis 자체는 단일 서버이며 DB 복귀 조건은 해당 서버의 PostgreSQL 상태다.

[복귀 점검](../../srcs/ansible/roles/cloud_pg_failback/files/failback.py)은 약 30초마다 수행한다. 현재 Primary에서만 인벤토리·시스템 ID·타임라인·리더·쿼럼 복제 및 WAL 재생 위치를 확인한다. 멤버 누락, 예정된 전환·재시작, 일시정지, 복제 지연, 연속 관측 중단 시 대기한다. 기본 300초 연속 정상이어야 하며 잠금 안에서 다시 확인한 뒤 [Patroni의 계획 전환](https://patroni.readthedocs.io/en/latest/rest_api.html#switchover-and-failover)을 요청한다. 요청한 노드는 응답 유실 시에도 기본 1800초간 재시도하지 않는다. 각각 cloud_pg_stable_seconds, cloud_pg_cooldown_seconds로 조정한다. 전환 중 쓰기 연결이 잠시 끊길 수 있다.

pgBackRest를 사용하면 모든 DB에 같은 저장소 설정을 유지한다. 자동 복귀는 WAL 아카이브 상태, 해당 DB의 전체 백업 이력, 진행 중인 백업과 저장소 조회 성공을 확인한다. 최초 전체 백업과 정기 백업은 현재 Primary의 /run/postgresql/team5-role.lock을 공유한다. 외부에서 직접 시작한 수동 백업은 이 잠금을 보장하지 않으므로 먼저 타이머를 중지한다. 기존 백업 설정에서 전환할 때는 `cloud.yml` 실행 시 기존 백업 설정과 Vault를 함께 전달해 백업 스크립트도 갱신한다. 백업 저장소 생성 및 복구 훈련은 별도 작업이다.

~~~bash
# 유지보수 시작 전. 이미 진행 중인 전환은 취소되지 않으므로 서비스 종료까지 확인한다.
ansible-playbook -i "$INV" playbooks/cloud-pg-failback.yml -e '{"cloud_pg_failback":false}'
# 작업 후 재활성화
ansible-playbook -i "$INV" playbooks/cloud-pg-failback.yml -e '{"cloud_pg_failback":true}'
~~~

실제 AWS 인수 시 각 서버의 `systemctl status team5-pg-failback.timer`와 `journalctl -u team5-pg-failback.service`를 확인한다. 승인된 장애 시험에서 대체 Primary 승급, 선호 노드 재합류, 백업 중 전환 보류, 복귀 후 단일 리더·전체 복제·HAProxy 쓰기 재연결·WAL 보관과 복원 성공을 확인한다. 로컬 모의 시험만으로 운영 전환을 보증하지 않는다.

## 8. 네이티브 클라우드 pgBackRest 백업과 복원 검증

PostgreSQL 3대에서 기존 Ansible 역할과 systemd 타이머를 사용한다. Jenkins, GitOps, Airflow, 하이브리드 경로에는 새 배포 작업이 없다. 2차에서 백업을 선택한 경우 8.1절의 활성화를 반복하지 않는다. 8.2~8.3절은 항상 수동으로 실행한다.

### 8.1. 준비와 예약 백업

1. #430에서 서울 리전의 전용 버킷 `team5-shop-cloud-pgbackrest`를 준비하고 PostgreSQL EC2 3대에만 IAM 인스턴스 프로필을 연결한다. 버킷 목록 조회 및 `postgresql/` 아래 백업·WAL 읽기, 쓰기, 삭제와 멀티파트 처리 권한 및 S3 경로를 확인한다. 버킷 버전 관리는 끄고 보관 기간을 단축하는 S3 수명 주기 규칙을 적용하지 않는다. 클라우드 삭제 시 백업 버킷은 보존한다.
2. 1절의 `cloud.yml`로 기본 클러스터를 먼저 구축한다. 5절의 앱 DB, 테이블 및 pgvector를 준비해야 아래 복원 검증을 통과한다. 활성화 전 Patroni의 장애 전환 상태와 점검 시간을 확인한다. 기존 DB 배포 절차를 다시 실행하며 `archive_mode` 변경 시 순차 재시작이 발생할 수 있다.
3. 관리 WSL에서 1절과 동일한 작업 경로와 전체 cloud 인벤토리를 사용한다. `--limit`은 사용하지 않는다. VM용 S3 키·엔드포인트 변수를 넘기지 않는다. 기존 PostgreSQL 관리자 및 복제 비밀번호는 대화형으로 입력하거나 기존 Vault에서 제공한다. SSH 개인키와 비밀번호는 Git 외부에 둔다.

~~~bash
BACKUP=(-i "${INV:?cloud hosts.generated.json 필요}" playbooks/cloud-postgresql-backup.yml)
ansible-playbook "${BACKUP[@]}" --tags contract
ansible-playbook "${BACKUP[@]}"
~~~

`--tags contract`는 인벤토리 및 입력만 확인한다. [백업 플레이북](../../srcs/ansible/playbooks/cloud-postgresql-backup.yml)은 [AWS 설정](../../srcs/ansible/roles/postgresql_backup/templates/pgbackrest.conf.j2)의 `repo1-s3-key-type=auto`로 EC2 임시 자격 증명을 사용한다. [저장소 사전 점검](../../srcs/ansible/roles/postgresql_backup/tasks/cloud-repository.yml)은 임시 설정으로 기존 구성과 저장소를 확인한다. 빈 경로 또는 기존 시스템 ID와 일치하는 team5 저장소만 허용한다. 인프라 재생성으로 시스템 ID가 달라졌다면 기존 저장소에 강제로 초기화하지 말고 복구 여부를 먼저 결정한다.

- 최초 전체 백업 후 매일 한국 시각 00시에 현재 Primary에서만 실행한다. 일요일은 전체, 나머지 요일은 증분이다. 서버가 꺼져 있으면 해당 시각에 백업되지 않으며 persistent 타이머가 기동 후 누락된 실행을 한 번 보완할 수 있다.
- [기존 타이머](../../srcs/ansible/roles/postgresql_backup/files/team5-pg-backup.timer)와 [백업 프로그램](../../srcs/ansible/roles/postgresql_backup/templates/run-backup.sh.j2)은 7절의 복귀 잠금을 공유한다. 복제본은 백업을 건너뛴다. WAL은 완성된 세그먼트를 S3에 보관한다.
- pgBackRest가 최근 전체 2세트와 필요한 증분·WAL을 관리한다. 세 번째 전체 백업이 완료되면 가장 오래된 전체 세트와 그에 의존하는 증분이 만료 대상이다. 기간 기준 14일 보장은 없다. 버전 관리가 꺼져 있어 만료된 객체를 S3 이전 버전에서 복구할 수 없다.

### 8.2. 수동 점검

~~~bash
ansible-playbook -i "$INV" playbooks/cloud-postgresql-verify.yml
~~~

[검증 플레이북](../../srcs/ansible/playbooks/cloud-postgresql-verify.yml)은 세 서버의 설정·타이머·시스템 ID와 현재 Primary의 WAL 아카이빙, 정상 전체 백업 유무를 확인한다. Primary에서 `pgbackrest verify`를 한 번 실행해 저장소를 검사한다. S3 읽기 비용과 I/O가 발생할 수 있다. 백업이 실행 중이면 끝난 뒤 재시도한다. 실행 이력은 각 서버에서 `journalctl -u team5-pg-backup.service`와 `sudo -u postgres pgbackrest --config=/etc/pgbackrest/team5.conf --stanza=team5 info`로 확인한다.

### 8.3. 수동 격리 복원 훈련

[복원 플레이북](../../srcs/ansible/playbooks/cloud-postgresql-restore.yml)은 운영 데이터 교체나 승격을 수행하지 않는다. Redis 호스트를 제외하고 현재 스트리밍 중인 복제본 하나를 직접 지정한다. 아래 postgresql-02는 예시다. 백업·전환·고부하 작업과 겹치지 않게 선택하고 CPU·메모리와 WAL 재생에 필요한 디스크 여유를 확인한다. 필요하면 7절의 자동 복귀를 일시 중지하고 종료 후 다시 켠다.

~~~bash
DRILL=(-i "$INV" playbooks/cloud-postgresql-restore.yml -e cloud_restore_host=postgresql-02)
ansible-playbook "${DRILL[@]}" --tags contract
# 가장 최근에 완료된 정상 백업의 최초 일관 시점
ansible-playbook "${DRILL[@]}"
# 특정 시각 검증은 복원 가능한 과거 ISO 8601 시각을 별도로 지정
ansible-playbook "${DRILL[@]}" -e "cloud_restore_time=${POINT:?예시 2026-12-29T08:24:00+09:00}"
~~~

- 시각을 지정하면 그보다 앞서 완료된 최신 백업을 선택한다. 목표 도달에 필요한 WAL과 타임라인 기록이 있어야 한다. 시간대가 없거나 미래인 시각, 이전 백업 부재, 복구 정지 지점 미확인 등은 실패로 처리한다.
- [검증 전용 서비스](../../srcs/ansible/roles/cloud_postgresql_restore/tasks/main.yml)는 systemd 임시 사용자 team5-drill, 전용 디렉터리, 별도 IPC와 Unix 소켓 55432를 사용한다. 운영 PGDATA, Patroni 설정과 소켓을 차단하고 TCP 수신·WAL 업로드·외부 복제 연결을 비활성화한다. 별도 EC2가 없으며 기존 EC2의 IAM 프로필을 사용한다.
- [검증 코드](../../srcs/ansible/roles/cloud_postgresql_restore/files/drill.py)는 백업 원본 크기의 2배에 여유 공간(전체의 20% 또는 2GiB 중 큰 값)을 더한 용량을 사전 검사한다. 복구 정지와 읽기 전용 상태, airflow·mlflow 접속, team5_shop의 주요 테이블 및 pgvector 연산을 확인한다. 검증 결과로 백업 라벨·목표·재생 LSN을 출력한다.
- 확인 후 검증용 PostgreSQL을 종료하고 이번에 만든 임시 데이터만 정리한다. 강제 종료나 정지 실패 시 잔여 디렉터리가 있을 수 있다. `systemctl status team5-pg-drill.service`와 `/var/lib/team5-pg-drill/`을 확인하고 프로세스가 종료됐는지 확인하기 전에는 삭제하지 않는다. 운영 전환과 전체 클러스터 유실 복구는 별도 절차다.
