# MLO01-FINAL-5TEAM 인프라

홈서버에서 시작해 하이브리드(홈서버 + AWS), AWS 클라우드로 확장합니다. 세 환경은 Ubuntu 24.04 LTS를 기준으로 하며, VM 생성·AWS 자원 생성·서비스 설치 중 필요한 작업만 선택하도록 설계합니다.

쇼핑·추천 서비스의 웹 요청은 Django와 FastAPI가 처리합니다. Spark가 Kafka의 행동 이벤트를 판정해 정제 토픽에 발행합니다. Redis 컨슈머는 정제 토픽에서 최신 상태를 반영하고, Delta 적재 작업은 원본·정제 토픽에서 이력을 저장합니다.

## #137 실측 기반 배치와 비용

내부망·하이브리드·전체 AWS 배치도는 `doc#171`의 `docs/인프라_아키택처.md`에서 관리합니다. [인프라 아키텍처 원본과 배치도 3장](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0836ad26363027bb2786f13870140a5bad540ec8/docs/인프라_아키택처.md)

인프라 팀이 정한 서비스 위치, AWS 기동 시점, 워커 사양의 근거는 아래 문서에 기록합니다. [#137 배치와 설계 근거](docs/architecture/홈서버_11월_아키텍처와_설계근거.md#실측-기반-배치-검토) · [실측 자료](docs/architecture/cost/AWS·홈서버_Kubernetes_비용_계산.md#실측-범위와-미확인-항목) · [이슈 #137](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/issues/137)

12월 3일 오전 11시 13분에 저장한 견적은 하이브리드에서 웹·재학습을 AWS에, 추론을 내부망에 둔 당시 배치를 계산합니다. [이전 배치 견적 시트(12월 3일 11:13)](https://docs.google.com/spreadsheets/d/1qHicv-M3oH7cJn0Tev_z8NAXzktu6CqA21uHO8P8sVY/edit?gid=1691077440#gid=1691077440) · [견적에 포함된 항목](docs/architecture/cost/AWS·홈서버_Kubernetes_비용_계산.md#실측-기반-견적-검토)

## #84 초기 배치 비교

아래 표와 그림 세 장은 11월 26일 비교 당시의 구성입니다. 당시 하이브리드안은 웹 요청을 홈서버에서 받고 일 마감 작업만 AWS로 옮겼습니다.

| 구성 | 서버 | 웹·실시간 처리 위치 | 선택 근거 |
|---|---|---|---|
| 홈서버 | 물리 PC 5대 | 강의장 홈서버 | 기존 장비와 공유 저장소로 운영해 추가 클라우드 지출을 줄입니다. 외부 접속은 강의장 회선에 의존합니다. |
| 홈서버 중심 하이브리드 | 홈서버 5대 + 일 마감용 EC2 1대 | 강의장 홈서버 | 마감 작업을 AWS로 옮겨 웹과 배치가 홈서버 자원을 두고 경쟁하는 시간을 줄입니다. |
| AWS 전체 배포 | EC2 9대 | AWS | 웹·데이터 처리를 AWS에 배치해 강의장 회선에 대한 의존을 줄입니다. |

### 1. 홈서버

![홈서버 PC 5대의 서비스 배치와 데이터 흐름](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/3e3903ad77d94e09c33d412feeee5514b294c73e/infra/docs/architecture/홈서버_클러스터_배치.png?raw=true)

Cloudflare를 통해 강의장 홈서버에 접속합니다. 웹 서비스와 데이터 처리는 기존 장비에서 운영합니다.

### 2. 홈서버 중심 하이브리드

![홈서버와 AWS 일 마감 워커의 역할 및 기동 시점](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/3e3903ad77d94e09c33d412feeee5514b294c73e/infra/docs/architecture/홈서버_AWS_하이브리드_배치.png?raw=true)

하루치 재생이 끝나면 AWS 워커가 품질 검사와 집계를 수행합니다. 결과를 S3에 게시한 뒤 워커를 중지합니다.

### 3. AWS 전체 배포

![AWS EC2 9대의 사양과 웹·데이터·관리 접속 경로](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/3e3903ad77d94e09c33d412feeee5514b294c73e/infra/docs/architecture/AWS_전체_배포_EC2_9대.png?raw=true)

서비스는 AWS에서 운영하며 웹 요청과 관리자 접속에 서로 다른 진입점을 사용합니다.

PC별 자원 산정, 카나리 배포 여유분, AWS가 웹 요청을 받는 팀 목표안과의 차이는 상세 문서에서 확인할 수 있습니다. [아키텍처와 설계 근거](docs/architecture/홈서버_11월_아키텍처와_설계근거.md) · [Kubernetes 자원 배치 계획](docs/architecture/cost/AWS·홈서버_Kubernetes_비용_계산.md)

## 운영 Ansible 구성 계획

[On-Premises Inventory](srcs/ansible/inventories/onprem/hosts.yml)의 `onprem` 그룹에 VM 12대를 등록했습니다. `controlplane` 1대, `workers` 4대, `redis_servers` 1대, `postgresql` 3대, `kafka` 3대입니다. `infra/srcs/ansible/`에서 `ansible-inventory -i inventories/onprem/hosts.yml --graph onprem`으로 대상 목록을 확인합니다. 하이브리드와 전체 AWS 배포는 별도 인벤토리에서 같은 플레이북을 사용할 계획입니다.

Ansible 실행 환경에서 각 서버의 사설 주소로 SSH 접속할 수 있어야 합니다. On-Premises와 AWS를 함께 배포할 때는 VPN을 통해 양쪽 주소에 접근합니다. 접속 IP와 SSH 포트는 각각 `ansible_host`, `ansible_port`에 지정하고, 서비스의 수신 포트는 해당 역할의 설정으로 관리합니다. 위치별 접속 설정과 서비스별 공통 설정은 `group_vars/`에 둡니다.

서비스별 플레이북으로 필요한 작업을 선택합니다. 예를 들어 `ansible 'onprem:&kafka' -i inventories/onprem/hosts.yml --list-hosts`로 On-Premises Kafka 브로커 3대를 확인합니다. PostgreSQL 클러스터를 구성할 때는 `postgresql.yml`에서 PostgreSQL·Patroni·etcd·HAProxy 대상 전체를 함께 지정합니다.

PostgreSQL 배포 진입점은 [`playbooks/postgresql/postgresql.yml`](srcs/ansible/playbooks/postgresql/postgresql.yml)입니다. On-Premises의 `postgresql-01`, `postgresql-02`, `postgresql-03`은 각각 PostgreSQL·Patroni·etcd와 HAProxy를 실행합니다. 각 HAProxy는 쓰기 포트 `5000`에 들어온 연결을 Patroni의 `/primary` 검사에 통과한 DB로 전달합니다. 배포 전 SSH 접속 정보와 DB 관리자·복제 계정의 비밀번호를 준비합니다.

### On-Premises 전체 배포

[`playbooks/onprem.yml`](srcs/ansible/playbooks/onprem.yml)은 VM 12대의 사양과 sudo 권한을 먼저 확인한 뒤 PostgreSQL·Patroni·etcd·HAProxy 3대, Kafka 3대, Redis 1대, Kubernetes 5대를 순서대로 구성합니다. 이미 개별 배포한 서비스에도 기존 플레이북을 다시 적용하므로 같은 DB·Redis 비밀번호를 사용합니다.

관리 WSL에서 배포 키가 12대의 VM 계정에 등록돼 있어야 합니다. 아래 명령은 DB 3대의 전용 SSH 호스트 키 파일과 WSL의 기본 `known_hosts`를 함께 읽습니다. 나머지 9대의 지문도 기본 파일에 확인해 둡니다. `infra/srcs/ansible/`에서 실행합니다.

```bash
ANSIBLE_CONFIG=./ansible.cfg ansible-playbook -i inventories/onprem/hosts.yml playbooks/onprem.yml \
  --private-key ~/.ssh/wsl-deploy-id_ed25519 \
  --ssh-common-args='-o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=~/.ssh/team5-onprem-postgresql.known_hosts ~/.ssh/known_hosts"' -K
```

`-K`는 sudo 비밀번호를 한 번 묻습니다. 플레이북은 Redis 비밀번호와 PostgreSQL 관리자·복제 비밀번호를 화면에 표시하지 않고 입력받습니다. Kubernetes 단계는 컨트롤 플레인·Calico·워커 가입과 노드 Ready 확인까지 수행합니다. 쇼핑몰 파드는 별도로 배포합니다.

### Kafka와 Redis 설치

`infra/srcs/ansible/`에서 필요한 서비스의 플레이북을 선택합니다. Kafka와 Redis는 각 VM의 운영체제 서비스로 실행합니다.

| 서비스 | On-Premises 대상 | 실행 방법 |
|---|---|---|
| Kafka | `kafka-01`~`kafka-03` (`.237`~`.239`) | [Kafka 플레이북](srcs/ansible/playbooks/kafka.yml)을 실행해 세 KRaft 멤버를 구성합니다. 각 노드는 브로커와 컨트롤러를 겸하며, 사설 주소의 9092는 클라이언트·브로커 통신에, 9093은 컨트롤러 통신에 사용합니다. |
| Redis | `redis` (`.233`) | [Redis 플레이북](srcs/ansible/playbooks/redis.yml)을 실행해 인증과 AOF 영속화를 사용하는 단일 서버를 구성합니다. 클라이언트는 사설 주소의 6379로 접속합니다. |

```bash
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
ansible-playbook -i inventories/onprem/hosts.yml playbooks/kafka.yml
ansible-playbook -i inventories/onprem/hosts.yml playbooks/redis.yml --ask-vault-pass -e "@$HOME/.config/team5/redis.vault.yml"
```

Kafka 설치 후 발행과 소비를 확인하려면 다음 명령을 실행합니다. 임시 토픽의 세 파티션마다 동기 복제본 3개가 준비되기를 기다리고, 보낸 메시지와 읽은 메시지를 대조한 뒤 토픽을 삭제합니다.

```bash
ansible-playbook -i inventories/onprem/hosts.yml playbooks/verify-kafka.yml
```

Redis VM은 Ubuntu 24.04를 기준으로 구성합니다. Redis 명령의 Vault 파일에는 문자열 변수 `redis_password`를 지정합니다. Spark와 FastAPI에도 같은 인증 정보를 전달합니다. Redis 피처의 압축 여부는 데이터를 쓰는 파이프라인에서 설정합니다.

Kafka의 `kafka_node_id`와 `kafka_cluster_id`는 데이터 디렉터리의 식별 정보입니다. 기존 클러스터를 재실행할 때 같은 값을 사용하고, 독립 AWS 클러스터를 만들 때는 별도의 클러스터 ID와 사설 주소를 지정합니다. 포트 9092·9093의 평문 통신 범위는 신뢰된 내부망으로 제한합니다. 토픽 자동 생성은 꺼져 있으므로 앱을 연결하기 전에 업무용 토픽을 생성합니다.

### VM 접속·사양 점검

Linux 또는 WSL의 `infra/srcs/ansible/`에서 [공통 점검 플레이북](srcs/ansible/playbooks/preflight.yml)을 실행합니다. SSH 계정은 `-u`, sudo 비밀번호 입력이 필요한 경우 `-K`를 사용합니다.

```bash
ansible-playbook -i inventories/onprem/hosts.yml playbooks/preflight.yml
ansible-playbook -i inventories/onprem/hosts.yml playbooks/preflight.yml --limit workers
```

호스트별로 게스트가 인식한 호스트명·vCPU·RAM, 루트 디스크 전체·사용 가능 용량을 출력하고 sudo의 UID가 0인지 확인합니다. 호스트명과 vCPU는 정확히 일치해야 하며, RAM은 기본적으로 기대 용량의 95~100%를 허용합니다. 운영체제가 예약한 메모리를 고려한 값으로, 환경별로 `preflight_memory_tolerance_pct`를 조정할 수 있습니다.

### Kubernetes 5대와 컨트롤 플레인의 Docker

| 대상 | 구성 |
|---|---|
| `control-plane` · `192.168.0.228` | Kubernetes 컨트롤 플레인, containerd, Docker Engine·CLI. 로컬 Docker 데몬 연결을 `sudo docker version`으로 확인합니다. |
| `k8s-01`~`k8s-04` · `192.168.0.229`~`.232` | containerd와 kubelet을 설치하고 컨트롤 플레인에 합류합니다. |

Ubuntu 24.04에서 Kubernetes `v1.36.7`과 Calico `v3.33.1`을 사용합니다. 다섯 노드의 kubelet은 `/run/containerd/containerd.sock`으로 파드를 실행합니다. Docker에서 만든 이미지를 워커에서 사용할 때는 워커가 접근하는 레지스트리에 게시합니다. 다섯 노드의 swap을 끄고 `/etc/fstab` 항목과 systemd swap 유닛의 재활성화를 막습니다. 기존 swap 파일은 보존합니다.

Linux 또는 WSL에서 `infra/srcs/ansible/`로 이동한 뒤 아래 순서로 실행합니다. 인벤토리의 SSH 계정·포트는 관리 PC의 접속 설정과 맞춰야 합니다. 게스트의 실제 호스트명이 `k8s-master`라면 `hosts.yml`의 `control-plane` 호스트 변수에 `expected_hostname: k8s-master`를 지정합니다.

```bash
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
ansible-playbook -i inventories/onprem/hosts.yml playbooks/preflight.yml --limit 'controlplane:workers'
ansible-playbook -i inventories/onprem/hosts.yml playbooks/kubernetes.yml
```

기본 파드 대역은 `10.244.0.0/16`, Service 대역은 `10.96.0.0/12`입니다. 처음 실행하기 전에 LAN·VPN·연결 예정인 AWS VPC 대역과 대조합니다. `k8s_pod_cidr`, `k8s_service_cidr`로 기본값을 바꿀 수 있고, VM 인터페이스에 나타나지 않는 원격 대역은 `k8s_reserved_cidrs` 목록에 넣어 중복 검사에 포함합니다. Calico는 노드의 Kubernetes InternalIP를 사용하고 IPv4 VXLAN으로 연결합니다.

설치 중에는 APT 저장소, Calico 배포 파일과 컨테이너 레지스트리에 접근할 수 있어야 합니다. 설치용 NAT를 제거한 뒤 새 워커나 파드가 이미지를 내려받으려면 내부 레지스트리 또는 별도의 외부 접속 경로가 필요합니다. 이 플레이북은 방화벽 규칙을 배포하지 않습니다. 운영 시에는 Kubernetes API·kubelet과 Calico 노드 간 VXLAN(`UDP 4789`) 등 실제로 사용하는 경로를 허용합니다. [Kubernetes 포트](https://kubernetes.io/docs/reference/networking/ports-and-protocols/) · [Calico 네트워크 요구사항](https://docs.tigera.io/calico/latest/getting-started/kubernetes/requirements)

마지막 단계에서 Calico와 CoreDNS의 준비 상태, 인벤토리 노드 5대의 `Ready`·내부 IP·역할·containerd 사용 여부를 확인합니다. 워커마다 표시하는 `allocatable_cpu`와 `allocatable_memory`는 Kubernetes가 파드에 할당할 수 있는 총량입니다. 재실행할 때는 기존 클러스터의 이름·주소·버전·네트워크 대역을 확인한 뒤 이미 가입한 노드를 건너뜁니다. [플레이북](srcs/ansible/playbooks/kubernetes.yml)

### 비공개 Docker Hub 이미지 인증

팀 이미지 `seonghyeonjo2/final-project`를 사용하는 파드는 같은 네임스페이스의 `team5-dockerhub` Secret을 참조합니다. Docker 계정의 **Account settings → Personal access tokens → Generate new token**에서 비공개 저장소를 읽을 수 있는 **Repo Read-only** 권한을 선택합니다. [Docker 토큰 권한](https://docs.docker.com/security/access-tokens/reference/) · [Kubernetes 비공개 레지스트리 인증](https://kubernetes.io/docs/tasks/configure-pod-container/pull-image-private-registry/)

클러스터에 연결된 Linux/WSL 터미널에서 `NS`를 실제 배포 네임스페이스로 지정하고 다음을 실행합니다. 토큰은 입력 프롬프트에 붙여넣습니다. 같은 명령으로 만료된 토큰을 교체할 수 있습니다.

```bash
(
  set -euo pipefail
  : "${NS:?NS에 배포 네임스페이스를 지정하세요}"
  python3 -c '
import base64, getpass, json
token = getpass.getpass("Docker Hub Repo Read-only token: ")
if not token:
    raise SystemExit("Token is empty")
auth = base64.b64encode(("seonghyeonjo2:" + token).encode()).decode()
print(json.dumps({"auths": {"https://index.docker.io/v1/": {"auth": auth}}}))
' | kubectl -n "$NS" create secret generic team5-dockerhub \
      --type=kubernetes.io/dockerconfigjson --from-file=.dockerconfigjson=/dev/stdin \
      --dry-run=client -o yaml | kubectl -n "$NS" apply --server-side -f -
  kubectl -n "$NS" get secret team5-dockerhub -o jsonpath='{.type}{"\n"}'
)
```

마지막 출력은 `kubernetes.io/dockerconfigjson`입니다. 이 Secret은 파드의 초기화·앱 컨테이너와 Airflow 태스크, Spark 판정·Delta 실행기가 이미지를 받을 때 사용합니다.

### 쇼핑몰 시연용 Quick Tunnel

[프론트 Service](srcs/kubernetes/frontend/service.yaml)를 먼저 만들고 같은 네임스페이스에 [Quick Tunnel Deployment](srcs/kubernetes/cloudflared/deployment.yaml)를 적용합니다. 터널 파드는 외부 DNS로 Cloudflare 주소를 조회하고, Kubernetes가 환경변수로 전달한 `frontend` Service의 IP와 포트로 쇼핑몰 요청을 보냅니다. Service는 요청을 프론트 파드의 Nginx 포트 `8080`으로 전달합니다. `kubectl logs -f deployment/cloudflared`로 현재 임시 주소를 확인합니다.

### 쇼핑몰 프론트 배포

`dev`의 `web/Dockerfile`로 빌드한 `seonghyeonjo2/final-project:web-v1`을 Django, 정적 파일 초기화 컨테이너, 장바구니 워커가 함께 사용합니다. [프론트 Deployment](srcs/kubernetes/frontend/deployment.yaml)

같은 네임스페이스에 `frontend-env` Secret을 준비합니다. Django 기동에는 `DJANGO_SECRET_KEY`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`가 필요합니다. `DJANGO_ALLOWED_HOSTS`에는 `localhost`와 서비스 호스트명, 외부 접속 호스트명을 쉼표로 구분해 넣습니다. 임시 터널 주소가 매번 바뀌는 시연에서는 `.trycloudflare.com`으로 해당 하위 도메인을 허용할 수 있습니다. 장바구니·행동 이벤트에 사용할 `REDIS_URL`, `KAFKA_BOOTSTRAP_SERVERS`를 지정합니다.

On-Premises에서는 Django와 장바구니 워커가 공유하는 `frontend-env`에 다음 세 값을 설정합니다.

```dotenv
POSTGRES_HOST=192.168.0.234,192.168.0.235,192.168.0.236
POSTGRES_PORT=5000
POSTGRES_TARGET_SESSION_ATTRS=read-write
```

새 DB 연결에서 첫 주소에 접속할 수 없으면 PostgreSQL 드라이버가 다음 주소를 시도합니다. 기존 배포의 Secret을 변경했다면 같은 네임스페이스에서 `kubectl rollout restart deployment/frontend deployment/cart-worker`로 두 앱의 환경변수를 갱신합니다. 장애 전환 후에는 새 장바구니 쓰기가 성공하는지 확인합니다. 끊긴 연결에서 이미 실행 중이던 요청은 실패할 수 있습니다.

앱 릴리스마다 같은 이미지와 DB 설정으로 `python manage.py migrate --noinput`을 한 번 수행합니다. 이후 `infra/`에서 `kubectl apply -f srcs/kubernetes/frontend/`로 적용합니다. Nginx 설정을 바꾼 뒤에는 `kubectl rollout restart deployment/frontend`로 다시 읽힙니다.

[프론트 HPA](srcs/kubernetes/frontend/hpa.yaml)는 Metrics Server의 CPU 지표를 사용해 파드를 1~3개로 조절합니다. 평균 사용률 목표는 CPU 요청량(파드당 300m)의 60%입니다. 배포한 네임스페이스에서 `kubectl get hpa frontend -w`로 측정값과 복제 수를 확인합니다.

### 장바구니 워커 배포

[장바구니 워커](srcs/kubernetes/cart-worker/deployment.yaml)는 프론트와 같은 Django 이미지와 `frontend-env` Secret을 사용합니다. DB 마이그레이션을 마친 뒤 프론트와 같은 네임스페이스에서 `infra/` 기준으로 `kubectl apply -f srcs/kubernetes/cart-worker/`를 실행합니다. 워커는 PostgreSQL에 커밋된 장바구니 행동을 Redis에 반영하며 프론트 복제 수와 독립적으로 실행됩니다.

### FastAPI 백엔드 배포

FastAPI는 `web/recommendation_api`에서 빌드한 `seonghyeonjo2/final-project:api-v1`을 사용합니다. [백엔드 Deployment](srcs/kubernetes/backend/deployment.yaml)

프론트와 같은 네임스페이스에 다음 입력을 준비합니다.

- `recommendation-token` Secret의 `recommendation_token` 키에 비어 있지 않은 ASCII 토큰을 저장합니다. Django와 FastAPI는 같은 파일을 읽습니다. Django의 연결 주소는 Deployment에서 `backend:80`으로 설정합니다.
- `backend-env` Secret에 실제 `REC_FEATURE_REDIS_URL`, `KAFKA_BOOTSTRAP_SERVERS`, `CONVERSION_DATABASE_DSN`을 설정합니다. 추천 모델 묶음을 사용할 때는 `REC_BUNDLE_BUCKET`, `REC_CURRENT_KEY`, `REC_RELATION_DSN`을 함께 설정하고 객체 저장소 접근 권한을 제공합니다.
- 구매 전환 모델 파일을 담은 `conversion-models` PVC를 준비합니다. 파드가 `/models/conversion`으로 읽기 전용 마운트합니다. 여러 워커로 확장하려면 해당 워커들이 같은 모델을 읽을 수 있는 볼륨을 사용합니다.

`infra/`에서 `kubectl apply -f srcs/kubernetes/backend/`를 실행하고 변경된 프론트 Deployment도 적용합니다.

[백엔드 HPA](srcs/kubernetes/backend/hpa.yaml)는 프론트와 같은 Metrics Server를 사용해 FastAPI 파드를 1~3개로 조절합니다. 평균 사용률 목표는 파드당 CPU 요청량 `1400m`의 60%인 `840m`입니다. 배포한 네임스페이스에서 `kubectl get hpa backend -w`로 사용률과 복제 수를 확인합니다.

### 프론트·백엔드 HPA 공용 Metrics Server

`infra/`에서 클러스터당 한 번 적용합니다. [Metrics Server v0.9.1 공식 배포본](https://github.com/kubernetes-sigs/metrics-server/releases/tag/v0.9.1)을 사용하며, kubelet 서버 인증서는 클러스터 CA로 검증합니다. kubeadm 기본 자체 서명 인증서를 쓰는 노드는 먼저 클러스터 CA가 서명하고 해당 노드 InternalIP가 SAN에 포함된 kubelet 서버 인증서를 준비합니다. kubeadm의 `serverTLSBootstrap` 방식을 사용할 경우 노드 신원과 요청 주소를 확인한 뒤 kubelet-serving CSR을 승인합니다.

```sh
kubectl apply -f srcs/kubernetes/metrics-server/components.yaml
kubectl wait --for=condition=Available apiservice/v1beta1.metrics.k8s.io --timeout=120s
kubectl top pods
kubectl get hpa frontend backend -w
```

마지막 두 명령은 앱이 배포된 네임스페이스에서 실행합니다. 실제 CPU 값이 두 HPA의 `TARGETS`에 표시되는지 확인합니다.

### 이벤트 재생 수동 실행

`event-replay` Job을 생성하면 기존 이미지의 `reco.replay_parquet`가 Parquet 한 파일을 끝까지 읽어 원본 Kafka 토픽에 발행하고 종료합니다. Kafka 키는 Spark 행동 판정과 같은 사용자 ID입니다. Job은 CPU 1 vCPU와 메모리 256Mi를 요청합니다. [Job YAML](srcs/kubernetes/replay/job.yaml) · [dev 재생기](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/data-pipeline/reco/replay_parquet.py)

1. Spark 판정과 같은 네임스페이스를 `NS`로 지정합니다. `redis-consumer-run`의 `RUN_ID`, `ACTION_TOPIC`, `DATA06_REPLAY_SPEED`가 실행할 재생과 일치하는지 확인하고 해당 원본 토픽을 준비합니다. 독립된 새 재생에는 새 실행 ID와 토픽을 사용합니다. 실행 중인 판정·Redis 컨슈머·Delta 파드는 시작할 때 ConfigMap을 읽으므로, 설정을 바꿨다면 새 설정으로 기동한 뒤 재생합니다.
2. `delta-state` PVC의 `releases/<RUN_ID>/workload.parquet`에 입력 파일을 준비합니다. 이 파일 한 개를 파드의 `/input/events.parquet`로 읽습니다. 다른 위치의 파일을 쓰려면 Job 사본의 `subPathExpr`에 PVC 기준 상대 경로를 적습니다. 입력은 이벤트 시각·원본 파일명·원본 행 번호 순으로 정렬한 Parquet이어야 합니다. 하루치만 발행하려면 사본의 `args` 끝에 `--start`, 시작 UTC 시각, `--end`, 종료 UTC 시각을 각각 인자로 추가합니다. 시작은 포함하고 종료는 제외합니다.
3. `infra/`에서 다음 명령으로 한 번 실행합니다. 마지막 `kafka_acknowledged` 로그의 `emitted`를 예상 건수와 대조하고, Job이 `Complete`인지 확인합니다. 일 마감은 Spark 판정과 Delta 적재가 해당 범위의 오프셋까지 처리한 뒤 진행합니다.

```sh
kubectl -n "$NS" create -f srcs/kubernetes/replay/job.yaml
kubectl -n "$NS" logs -f job/event-replay
kubectl -n "$NS" get job event-replay
```

Job 이름은 네임스페이스마다 `event-replay`로 고정합니다. 다음 입력을 재생할 때는 이전 Job의 종료 상태와 로그를 확인한 뒤 `kubectl -n "$NS" delete job event-replay`로 정리하고 새 Job을 생성합니다. 중간에 실패하면 이미 발행된 이벤트가 남을 수 있습니다. 재생기에는 파일 내 발행 위치를 복원하는 체크포인트가 없으므로 원본 토픽의 발행 범위를 확인하고 다음 입력 범위를 정합니다. 웹의 공용 Redis 재생 시계와 날짜 경계에서의 일시정지는 `dev` 재생기의 별도 대화형 모드에서 제공합니다.

### Spark 행동 판정

`spark-decision`은 `dev`의 `stream.py --stage decision --continuous`로 원본 Kafka 토픽을 읽고 상태·거부 사유·원본 오프셋을 정제 토픽의 같은 파티션 번호에 발행합니다. `dev`의 기본 설정은 Spark 상태 저장, Kafka 트랜잭션 발행, 1초 트리거, 트리거당 최대 1,000개 오프셋입니다. 드라이버는 1.5 vCPU·3 GiB, 실행기 2개는 각각 2 vCPU·4 GiB를 요청합니다. 판정 작업 한 벌의 합계는 **5.5 vCPU·11 GiB**입니다. [판정 YAML](srcs/kubernetes/spark/decision.yaml) · [공통 Spark 자원](srcs/kubernetes/spark/resources.yaml) · [dev 판정 코드](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/data-pipeline/data06/refined.py)

1. 아래 Delta 적재 절의 `seonghyeonjo2/final-project:spark-stream-v1` 이미지, `delta-state` 공유 PVC, `delta-rustfs-credentials` Secret을 준비합니다. 드라이버·실행기가 같은 PVC의 `/state`와 RustFS에 접근해야 합니다. [이미지와 저장소 준비](#kafka--delta-적재)
2. 같은 네임스페이스의 `redis-consumer-run` ConfigMap에 `RUN_ID`, `ACTION_TOPIC`, `REFINED_TOPIC`, `DATA06_REPLAY_SPEED`를 지정합니다. 실행 ID는 영문 소문자·숫자·하이픈으로 구성하고, 서로 다른 두 토픽을 같은 파티션 수로 미리 만듭니다. 하나의 정제 토픽에는 판정 드라이버를 하나만 실행합니다.
3. `NS`를 Redis 컨슈머와 같은 네임스페이스로 지정하고 `infra/`에서 아래 명령을 실행합니다. 실행기 2개가 뜨고 원본 이벤트가 들어온 뒤, 정제 토픽을 `read_committed`로 읽어 `run_id`, `status`, `origin_partition`, `origin_offset`을 확인합니다.

```sh
kubectl -n "$NS" apply -f srcs/kubernetes/spark/resources.yaml -f srcs/kubernetes/delta/storage.yaml -f srcs/kubernetes/spark/decision.yaml
kubectl -n "$NS" logs -f deployment/spark-decision
```

실행기는 `kubectl -n "$NS" get pods -l app=spark-decision-executor`로 확인합니다. 처리 위치와 판정 상태는 `s3a://team5-shop-test/checkpoints/data08-crossvm/split/<RUN_ID>/decision-spark-checkpoint/`에, 판정 규칙과 체크포인트 위치를 기록한 파일은 PVC의 `/state/split/<RUN_ID>/`에 보관합니다. 재시작할 때는 같은 실행 ID·토픽·저장 경로·판정 규칙을 사용합니다. 이전 환경에서 이어갈 때는 해당 실행의 체크포인트와 PVC 상태 파일을 함께 준비합니다. [dev 드라이버 재시작 기록](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/data-pipeline/docs/week3-08-rustfs-crossvm-20261203/driver-restart.json)

### Kafka → Redis 피처 컨슈머

[컨슈머 Deployment](srcs/kubernetes/redis-consumer/deployment.yaml)는 재생용 정제 토픽을 읽어 단일 Redis VM의 DB0에 기록합니다. 이미지는 `dev`의 `data-pipeline/data06/Dockerfile`에서 빌드한 `seonghyeonjo2/final-project:data06-v1`입니다. 같은 네임스페이스의 `frontend-env` Secret에서 인증 정보가 포함된 Redis 접속 주소(`REDIS_URL`, 대상 `192.168.0.233:6379`)만 읽습니다.

배포 전에 같은 네임스페이스에 `redis-consumer-run` ConfigMap을 준비합니다. `RUN_ID`는 판정 작업과 같은 재생 ID, `ACTION_TOPIC`과 `REFINED_TOPIC`은 해당 실행에 사용할 원본·정제 토픽입니다. `DATA06_REPLAY_SPEED`는 재생·복구 작업과 같은 배속을 지정합니다. Redis 복구 완료 표시를 확인한 뒤 피처 쓰기를 시작합니다. 컨슈머 교체 시 기존 writer의 처리를 종료하고, 기존 오프셋 저장 방식이 SQLite라면 Kafka 그룹의 재시작 위치를 먼저 맞춥니다.

`infra/`에서 `kubectl apply -f srcs/kubernetes/redis-consumer/`로 배포합니다. 재시작 후 같은 그룹의 Kafka 오프셋을 이어받으려면 같은 재생 ID를 유지합니다. 초기 복제 수는 1개이며 최대 배속 시험에서 소비 지연과 CPU·메모리를 측정해 조정합니다.

### Kafka → Delta 적재

같은 재생의 원본·정제 Kafka 토픽을 읽어 내부 RustFS 버킷 `team5-shop-test`에 저장합니다. `dev` 커밋 `0331c73`의 `stream.py --stage delta --continuous`와 기존 Delta 병합 로직을 사용합니다. Kubernetes 이미지에서는 테이블 이름에 따라 아래 세 경로를 선택합니다. [dev 적재 코드](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/data-pipeline/data06/refined.py#L998) · [저장 경로 설정](srcs/kubernetes/delta/storage.yaml)

| 버킷 안의 경로 | 이 작업이 저장하는 테이블 |
|---|---|
| `bronze/shop_events/<실행ID>/` | 원본 행동 `bronze_behavior`, 기존 도구용 `raw` |
| `silver/shop_events/<실행ID>/` | 정제 행동 `silver_behavior`, 호환용 `refined`, 거부 기록 `rejected` |
| `gold/session_features/<실행ID>/` | 학습용 세션 피처 `gold_session_feature` |
| `checkpoints/data08-crossvm/layered-delta-v1/split/<실행ID>/delta-checkpoint/` | 두 Kafka 토픽의 처리 위치와 Spark 커밋 기록 |

**배포 준비**

1. `DEV_ROOT`를 커밋 `0331c7317a2eeb65b13cafcff90fe4b991eaf3aa`의 팀 저장소 체크아웃 경로로 지정합니다. 아래 명령은 현재 인프라 브랜치의 `infra/`에서 실행합니다. 판정·Delta 적재·재생기는 `seonghyeonjo2/final-project:spark-stream-v1`을 공유합니다. 로컬 태그 `team5/data06-delta:0331c73-medallion`은 일 마감 이미지의 빌드에 사용합니다.

   ```sh
   docker build -t team5/data06-dev:0331c73 -t seonghyeonjo2/final-project:data06-v1 -f "$DEV_ROOT/data-pipeline/data06/Dockerfile" "$DEV_ROOT"
   docker build -t team5/data06-delta:0331c73-medallion -t seonghyeonjo2/final-project:spark-stream-v1 srcs/kubernetes/delta
   ```

2. RustFS의 `team5-spark-delta` 계정에는 기존 Silver·체크포인트 정책과 **Bronze·Gold 경로 정책**이 필요합니다. 추가 정책 파일을 이 계정에 연결하고 드라이버와 실행기가 `192.168.0.83:9000`에 접근할 수 있게 합니다. 이 정책은 RustFS에서 관리합니다. [추가 권한](srcs/support/rustfs/delta-layer-access.json) · [기존 Spark 계정 정책](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/docs/week3-08-rustfs-crossvm-20261203/rustfs-policy-after.json)
3. 배포할 네임스페이스에 `redis-consumer-run` ConfigMap의 `RUN_ID`, `ACTION_TOPIC`, `REFINED_TOPIC`을 준비합니다. `delta-state`는 드라이버·실행기가 함께 마운트할 수 있는 ReadWriteMany PVC입니다. 이미지 사용자 UID 185가 `/state/split/<실행ID>`에 피처 정의와 체크포인트 위치 확인 파일을 기록할 수 있어야 합니다. `delta-rustfs-credentials` Secret에는 팀 Spark 계정의 JCEKS를 `rustfs-spark.jceks` 키로 넣습니다. 파일의 자격 증명 별칭은 `fs.s3a.access.key`, `fs.s3a.secret.key`입니다.

**실행과 확인** — 배포 네임스페이스를 `NS`로 지정한 뒤 다음을 실행합니다. 드라이버 1개가 실행기 2개를 생성합니다. 요청량은 드라이버 1.5 vCPU·3 GiB, 실행기당 2 vCPU·4 GiB입니다. 트리거는 30초, 한 번에 읽는 두 토픽의 오프셋은 합산 최대 4,000개입니다.

```sh
kubectl -n "$NS" apply -f srcs/kubernetes/spark/resources.yaml
kubectl -n "$NS" apply -f srcs/kubernetes/delta/storage.yaml
kubectl -n "$NS" apply -f srcs/kubernetes/delta/deployment.yaml
kubectl -n "$NS" logs -f deployment/delta-loader
```

새 실행은 그 실행의 원본·정제 토픽으로 시작합니다. 첫 데이터가 들어오면 로그의 `DATA06_CHECKPOINT`와 `DATA06_S3_MERGE`를 확인하고, 각 테이블 경로의 `_delta_log/`에 커밋이 생겼는지 확인합니다. 재시작할 때는 실행 ID·토픽·테이블 경로·체크포인트·PVC를 함께 유지합니다. 기존 단일 경로의 테이블을 옮길 때는 새 실행으로 처음부터 적재하거나, 기존 테이블과 체크포인트를 함께 이관합니다. 복구·후속 배치가 테이블을 읽을 때도 위 표의 실행별 경로를 사용합니다.

### 재생 하루 마감

UTC 하루치 재생이 끝나고 Kafka에서 Delta까지 처리된 시점에 [일 마감 Job](srcs/kubernetes/day-close/job.yaml)을 한 번 생성합니다. 품질 검사 → 대체 인기 목록 집계 → RustFS 게시 순서입니다. 입력은 앞의 Delta 적재 작업이 쓴 `silver/shop_events/<실행ID>/silver_behavior`입니다. 품질 검사와 집계는 완료 기록에 명시된 같은 Delta 버전을 읽습니다. [dev 품질 검사](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/data09/daily_quality_batch.py) · [dev 목록 생성·게시 규칙](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/data09/FALLBACK_POPULARITY.md)

| 단계 | 파드 안에서 수행하는 작업 | CPU·메모리 요청량 |
|---|---|---|
| `quality` | UTC 하루의 필수 검사 10개와 분포 검사 6개를 수행해 공유 볼륨에 감사 결과를 기록합니다. 차단 항목이 있으면 Job이 실패하고, 경고만 있으면 집계로 진행합니다. | 2 vCPU / 5 GiB |
| `rank` | 10월 Parquet와 고정 버전 Silver에서 최근 7일의 고유 구매자 수로 전체·카테고리별 상품 순위를 구합니다. 이 기간 중 11월 데이터는 같은 재생 실행의 Silver에 누적돼 있어야 합니다. 게시할 JSON과 SHA-256을 함께 보관합니다. | 2 vCPU / 4 GiB |
| `publish` | `team5-shop-test/fallback/<실행ID>/`에 목록과 체크섬을 올린 뒤 `manifest.json`을 갱신합니다. | 100m / 256Mi (초기 제안값) |

세 단계는 한 파드에서 순차 실행합니다. Spark는 `local[2]`로 실행하므로 이 Job을 위해 예약하는 최대 요청량은 **2 vCPU / 5 GiB**입니다. 품질 검사 기준은 하루치 6,395,377행에서 기록한 최대 RSS 4.29 GiB입니다. [자원 산정 근거](docs/architecture/cost/AWS·홈서버_Kubernetes_비용_계산.md)

**이미지 준비.** 앞 절의 Delta 이미지를 먼저 빌드합니다. `infra/`에서 `DEV_ROOT`를 커밋 `0331c7317a2eeb65b13cafcff90fe4b991eaf3aa`의 팀 저장소 경로로 지정한 뒤 실행합니다. 일 마감 Job은 `seonghyeonjo2/final-project:daily-batch-v1`을 사용합니다.

```sh
docker buildx build --load --build-context "team-dev=$DEV_ROOT" -t seonghyeonjo2/final-project:daily-batch-v1 srcs/kubernetes/day-close
```

**실행 입력.** Job을 Delta 적재와 같은 네임스페이스에 생성합니다. 기존 `delta-state` RWX PVC, `delta-storage` ConfigMap, `delta-rustfs-credentials` Secret을 사용합니다. PVC에서 UID 185가 읽고 쓸 수 있어야 하며 파일 잠금과 같은 파일시스템 안의 원자적 이름 변경을 지원해야 합니다. 게시 컨테이너에는 별도의 `fallback-publisher` Secret으로 `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`를 제공합니다. 이 계정에는 `fallback/<실행ID>/` 객체의 조회·조건부 쓰기 및 없는 객체를 판별할 수 있는 목록 권한이 필요합니다.

`job.yaml`을 작업용 파일에 복사한 뒤 `spec.template.metadata.annotations`의 첫 네 값을 채웁니다. `run-id`는 Delta 적재 실행 ID, `utc-day`는 마감할 데이터 날짜(`YYYY-MM-DD`), `completion-file`은 공유 볼륨의 검증된 `/state/.../processing-complete.json`, `october-parquet`은 기존 10월 기준 Parquet의 `/state/...` 또는 Spark 계정이 읽을 수 있는 `s3a://...` 경로입니다. 완료 기록은 해당 실행의 원본·정제 오프셋 범위와 Silver 버전을 담고, `complete_before_utc`가 마감일 다음 날 00:00 UTC 이상이어야 합니다. [dev 완료 기록 생성 코드](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/data06/session_outcomes.py#L131)

```sh
job=$(kubectl -n "$NS" create -f "$DAY_CLOSE_YAML" -o name)
kubectl -n "$NS" get "$job"
kubectl -n "$NS" logs "$job" -c quality
```

결과는 `/state/day-close/<실행ID>/<UTC날짜>/r<revision>/` 아래에 보관합니다. `quality/attempt-<attempt>/verification.json`에서 차단 원인을 확인하고, 원본 또는 적재 결과를 바로잡은 뒤 새 완료 기록과 증가시킨 `attempt`로 다시 제출합니다. 게시만 실패했으면 같은 입력·시도·수정 번호로 제출해 `staged/popular.json`과 체크섬을 재사용합니다. 이미 준비하거나 게시한 목록을 다른 입력으로 정정할 때는 `revision`을 올립니다. Job의 범위는 일 마감과 대체 목록 게시까지입니다. 원본 수정·재적재와 모델 학습 요청은 별도 작업입니다.

### Airflow 공통 재학습 DAG

Airflow 서버 한 파드가 `common_model_retraining`을 등록하고 KubernetesExecutor가 실행할 태스크마다 워커 파드를 하나씩 생성합니다. 재생 시각과 품질 감사가 고정된 요청으로 실행합니다. [배포 준비·DAG 실행 방법](docs/airflow/README.md) · [Kubernetes 매니페스트](srcs/kubernetes/airflow/components.yaml)

### MLflow 추적 서버

학습 파드는 같은 네임스페이스의 `http://mlflow:5000`으로 실험과 모델 버전을 기록합니다. MLflow는 추적 정보를 외부 PostgreSQL에, 모델 파일을 RustFS의 `s3://team5-shop-test/rec/`에 저장합니다. [이미지·Secret 준비와 배포 방법](docs/mlflow/README.md) · [Kubernetes 매니페스트](srcs/kubernetes/mlflow/components.yaml)

### 워커 파드 사용량 기록

[Prometheus](srcs/kubernetes/prometheus/components.yaml)는 워커를 자동으로 찾아 각 kubelet의 HTTPS `/metrics/resource`에서 15초마다 CPU·메모리 지표를 읽습니다. 예를 들어 첫 워커의 기본 주소는 `https://192.168.0.229:10250/metrics/resource`입니다. 각 워커의 kubelet 인증서는 클러스터 CA로 검증하며 인증서 SAN에 해당 내부 IP가 있어야 합니다. 데이터 PVC는 기본 StorageClass 또는 호환되는 5Gi 이상 PV가 필요합니다. AWS에서 gp3를 사용할 때는 gp3 StorageClass를 기본으로 지정하거나 PVC에 해당 이름을 지정합니다.

`infra/`에서 `kubectl apply -f srcs/kubernetes/prometheus/`로 배포합니다. `kubectl -n kube-system get pvc prometheus-data`에서 Bound를 확인하고, `kubectl -n kube-system port-forward svc/prometheus 9090:9090`으로 조회합니다. 수집 설정을 수정한 뒤에는 `kubectl -n kube-system rollout restart deployment/prometheus`로 반영합니다.

Prometheus에서 아래 식을 조회합니다. 현재 구성에서 첫 식은 정상 수집된 워커 4대를 보여야 합니다.

```promql
sum(up{job="worker-resource"})
sum by (namespace, pod) (rate(container_cpu_usage_seconds_total{job="worker-resource",pod!=""}[2m]))
sum by (namespace, pod) (container_memory_working_set_bytes{job="worker-resource",pod!=""}) / 1024^2
```

두 번째 식의 단위는 CPU 코어, 세 번째 식의 단위는 MiB입니다. 클러스터 내부 조회 주소는 `http://prometheus.kube-system.svc:9090`입니다.

### 워커별 프로세스 CPU·메모리

[Process Exporter](srcs/kubernetes/process-exporter/components.yaml)는 Linux 워커 `k8s-01`~`k8s-04`에 DaemonSet 파드를 하나씩 배치합니다. 각 파드는 워커의 `/proc`를 읽기 전용으로 열고, 등록된 그룹의 CPU·상주 메모리(RSS)·프로세스 수를 제공합니다. Grafana 본체는 `grafana`, 별도 실행 파일을 사용하는 Grafana 백엔드 플러그인은 `grafana-plugin` 그룹입니다. 수집하는 프로세스가 있는 워커에서 해당 그룹의 지표를 볼 수 있습니다.

`infra/`에서 아래 명령으로 배포합니다. Prometheus가 이미 실행 중이면 새 수집 설정을 읽도록 재시작합니다.

```sh
kubectl apply -f srcs/kubernetes/process-exporter/
kubectl apply -f srcs/kubernetes/prometheus/
kubectl -n kube-system rollout restart deployment/prometheus
kubectl -n kube-system rollout status daemonset/process-exporter
kubectl -n kube-system get pods -l app=process-exporter -o wide
```

마지막 명령에서 워커별로 파드 하나가 `Ready`인지 확인합니다. Prometheus 또는 Grafana Explore에서 첫 식은 `node`가 다른 네 대상에 대해 각각 `1`이어야 합니다. 두 번째 식은 프로세스 그룹별 사용 CPU 코어, 세 번째 식은 RSS 합계(MiB)입니다.

```promql
up{job="worker-process"}
sum by (node, groupname) (rate(namedprocess_namegroup_cpu_seconds_total{job="worker-process"}[2m]))
namedprocess_namegroup_memory_bytes{job="worker-process",memtype="resident"} / 1024^2
```

### Grafana에서 시험 지표 조회

[Grafana](srcs/kubernetes/grafana/components.yaml)는 `kube-system`에서 별도 파드로 실행하며, 시작할 때 위 Prometheus Service를 기본 데이터 소스로 등록합니다. 대시보드와 사용자 설정을 보관하는 `grafana-data` PVC의 초기 요청량은 1Gi입니다. 기본 StorageClass 또는 바인딩 가능한 PV를 준비합니다.

처음 설치할 때 관리자 암호가 든 로컬 파일을 준비하고 아래 첫 명령의 경로를 실제 파일 경로로 바꿉니다. `infra/`에서 실행합니다.

```sh
kubectl -n kube-system create secret generic grafana-admin --from-file=admin-password=/path/to/password-file
kubectl apply -f srcs/kubernetes/grafana/
kubectl -n kube-system rollout status deployment/grafana
kubectl -n kube-system port-forward svc/grafana 3000:3000
```

브라우저에서 `http://localhost:3000`을 열고 `admin`으로 로그인합니다. **Explore → Prometheus**에서 `up{job="worker-resource"}`를 실행하면 정상 수집 중인 워커마다 1이 표시됩니다. 위의 CPU·메모리 식도 같은 화면에서 조회할 수 있습니다.

## 폴더 구조

```text
infra/
├── docs/
│   ├── vm/                    # VMware 구축 문서
│   ├── ansible/environment/   # 설치 환경 설계 기록
│   ├── infra-routing/         # 소스 파일별 경로 안내
│   ├── architecture/          # 아키텍처 설계 근거와 배치도 3장
│   │   └── cost/              # 환경별 비용 계산과 자원 배치
│   ├── cost-planning/         # Spark 일 배치 품질 검사 자료
│   └── support/
│       ├── nextcloud/         # 팀 파일 공유 운영 문서
│       └── compatibility/     # 검증 결과와 실행 로그
└── srcs/
    ├── vm/                    # VMware에서 선택한 VM 생성
    ├── terraform/             # 환경별로 필요한 AWS 자원 묶음 생성
    ├── ansible/               # 대상 서버에 선택한 서비스 설치
    │   ├── ansible.cfg        # 공통 실행 설정
    │   ├── inventories/
    │   │   └── onprem/
    │   │       ├── hosts.yml  # 내부망 VM 12대와 서비스 그룹
    │   │       └── group_vars/ # 위치별·서비스별 변수 (추가 예정)
    │   ├── playbooks/         # 서비스별 실행 절차
    │   │   ├── postgresql/
    │   │   │   ├── postgresql.yml # PostgreSQL·Patroni·etcd·HAProxy 배포
    │   │   │   ├── postgresql-preflight.yml # 배포 전 검사
    │   │   │   └── verify-postgresql.yml    # 조회 전용 검증
    │   │   ├── kafka.yml
    │   │   ├── verify-kafka.yml
    │   │   ├── kubernetes.yml
    │   │   ├── redis.yml
    │   │   ├── spark.yml
    │   │   └── monitoring.yml
    │   └── roles/             # 홈서버와 AWS에서 공유하는 설치·설정 작업
    └── support/               # 팀 지원 작업
        ├── nextcloud/         # 팀 파일 공유
        └── compatibility/     # Kafka·Spark·Delta Lake·Feast 호환성 검사
```

VM 생성과 AWS 자원 생성의 실행 범위는 [인프라 작업 선택 기준](docs/infra-layout.md)에서 확인합니다.

[환경별 배치 계획](docs/architecture/cost/) · [호환성 검증 결과](docs/support/compatibility/README.md) · [검증 실행 파일](srcs/support/compatibility/) · [인프라 경로 안내](docs/infra-routing/README-ROUTING.md)
