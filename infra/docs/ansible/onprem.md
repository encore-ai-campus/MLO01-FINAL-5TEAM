# On-Premises VM 12대 배포

AWS 전용 인벤토리와 독립 Envoy 배포는 [#432 AWS 배포 절차](cloud.md)를 따른다.

[VM 12대](../vm/README.md)를 준비한 뒤 관리 WSL의 `infra/srcs/ansible/`에서 실행합니다. 실제 주소, 게스트 호스트명, SSH 계정, 기대 사양은 [인벤토리](../../srcs/ansible/inventories/onprem/hosts.yml)에 있습니다. `onprem`에는 컨트롤 플레인 1대, 워커 4대, PostgreSQL 3대, Kafka 3대, Redis 1대가 등록되어 있습니다. `hybrid`와 `cloud`는 인벤토리 디렉터리만 준비되어 있습니다.

## 접속 설정과 사전 점검

배포 공개키를 각 VM 계정에 등록하고, 확인한 호스트 키를 관리 WSL에 보관합니다. 아래 예시는 DB 3대의 지문을 전용 파일에서, 나머지 9대의 지문을 기본 `known_hosts`에서 읽습니다. 파일 경로는 관리 PC에 맞춥니다. Linux 또는 WSL의 같은 Bash 세션에서 한 번 설정하면 아래 개별 플레이북도 같은 SSH 설정을 사용합니다.

```bash
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
export ANSIBLE_PRIVATE_KEY_FILE="$HOME/.ssh/wsl-deploy-id_ed25519"
export ANSIBLE_SSH_COMMON_ARGS='-o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=~/.ssh/team5-onprem-postgresql.known_hosts ~/.ssh/known_hosts"'
ansible-inventory -i inventories/onprem/hosts.yml --graph onprem
ansible-playbook -i inventories/onprem/hosts.yml playbooks/preflight.yml -K
```

`-K`는 sudo 비밀번호를 묻습니다. [점검 플레이북](../../srcs/ansible/playbooks/preflight.yml)은 호스트명·vCPU·root 권한을 확인하고 RAM은 기대값의 95~100%를 허용합니다. 루트 디스크는 전체·사용 가능 용량을 출력합니다. 특정 워커 그룹만 점검할 때는 `--limit workers`를 추가합니다.

## On-Premises 전체 배포

[통합 플레이북](../../srcs/ansible/playbooks/onprem.yml)은 Redis 비밀번호를 입력받고 VM 점검 → PostgreSQL·Patroni·etcd·HAProxy → Kafka → Redis → Kubernetes 순으로 실행합니다. PostgreSQL 단계에서는 서로 다른 관리자·복제 계정 비밀번호를 입력합니다. 재실행 시 기존 배포와 동일한 인증 정보를 사용합니다.

```bash
ansible-playbook -i inventories/onprem/hosts.yml playbooks/onprem.yml -K
```

## PostgreSQL 개별 배포

[On-Premises용 DB 플레이북](../../srcs/ansible/playbooks/postgresql/onprem.yml)은 관리자·복제 비밀번호를 입력받아 [클러스터 구축 및 검증](../../srcs/ansible/playbooks/postgresql/postgresql.yml)을 실행합니다. `postgresql-01`~`postgresql-03`은 PostgreSQL·Patroni·etcd·HAProxy를 함께 실행합니다. 각 HAProxy는 쓰기 포트 5000을 주 DB로, 읽기 포트 5001을 복제 DB로 연결합니다.

```bash
ansible-playbook -i inventories/onprem/hosts.yml playbooks/postgresql/onprem.yml -K
```

pgBackRest 백업은 별도로 활성화합니다. [변수 예시](../../srcs/ansible/inventories/onprem/backup-vars.example.yml)에 따라 HTTPS 객체 저장소와 인증 정보를 준비한 뒤 [백업 플레이북](../../srcs/ansible/playbooks/postgresql/backup.yml)을 실행합니다. 이 진입점은 DB 구축에 필요한 관리자·복제 변수도 전달받습니다. 초기 전체 백업을 확인한 뒤 한국 시각 자정에 현재 주 DB가 백업을 수행합니다.

## HAProxy 주 DB 전환 설정 유지

[12월 11일 PostgreSQL 계획 전환 실측 결과](../verification/haproxy-failover.md)에서 쓰기 경로의 설정 근거와 고부하 검증 범위를 확인할 수 있습니다.

일반 프로필(`haproxy_cdc_profile: false`)의 쓰기 포트 5000은 `/primary`를 검사하며, 역할 기본값과 템플릿에 다음 설정을 보관합니다.

```text
default-server inter 1s fastinter 500ms fall 1 rise 1 init-state fully-down on-marked-down shutdown-sessions
```

`haproxy_write_check_interval`, `haproxy_write_check_fast_interval`, `haproxy_write_check_fall`, `haproxy_write_check_rise`가 각각 `1s`, `500ms`, `1`, `1`입니다. 주 DB에서 제외된 서버의 기존 TCP 연결도 닫아 앱이 새 쓰기 경로로 재접속하게 합니다. 연결 종료 시 진행 중 요청이 실패할 수 있으므로 쓰기 재시도는 같은 이벤트 ID를 사용합니다. 읽기 포트 5001은 기존 `haproxy_check_interval: 2s`, `haproxy_check_fall: 3`, `haproxy_check_rise: 2`를 사용합니다. CDC 프로필은 기존 분기를 사용합니다.

12월 11일 서버 3대에 적용한 쓰기 설정을 소스에 반영했으므로, 위 PostgreSQL 플레이북으로 재배포할 때도 이 기본값으로 렌더링됩니다. 인벤토리에서 `haproxy_write_check_*`를 재정의하면 그 값이 우선합니다. 현재 서버 수정 전 사본은 각 VM의 `/etc/haproxy-postgresql/haproxy.cfg.before-infra02-retry`입니다.

격리 재시험에서는 2배속 재생 중 주 DB를 두 차례 계획 전환했습니다. 화면 행동 10건의 예측 누락·중복은 0건이고, 장바구니 두 개에 같은 이벤트 ID로 재시도한 뒤 각각 수량 1개를 확인했습니다. 백그라운드 피드백 복구의 일시적인 `PoolTimeout` 경고 1건은 남았습니다. 상세 원본은 저장소 루트 `outputs/rst146/week4-isolated-pg-retry-20261211.json`과 `week4-isolated-pg-retry-api-20261211.log`에 보관합니다.

## Kafka와 Redis 설치

`infra/srcs/ansible/`에서 필요한 서비스의 플레이북을 선택합니다. Kafka와 Redis는 각 VM의 운영체제 서비스로 실행합니다.

| 서비스 | On-Premises 대상 | 실행 방법 |
|---|---|---|
| Kafka | `kafka-01`~`kafka-03` (`.237`~`.239`) | [Kafka 플레이북](../../srcs/ansible/playbooks/kafka.yml)을 실행해 세 KRaft 멤버를 구성합니다. 각 노드는 브로커와 컨트롤러를 겸하며, 사설 주소의 9092는 클라이언트·브로커 통신에, 9093은 컨트롤러 통신에 사용합니다. |
| Redis | `redis` (`.233`) | [Redis 플레이북](../../srcs/ansible/playbooks/redis.yml)을 실행해 인증과 AOF 영속화를 사용하는 단일 서버를 구성합니다. 클라이언트는 사설 주소의 6379로 접속합니다. |

```bash
ansible-playbook -i inventories/onprem/hosts.yml playbooks/kafka.yml -K
ansible-playbook -i inventories/onprem/hosts.yml playbooks/redis.yml -K --ask-vault-pass -e "@$HOME/.config/team5/redis.vault.yml"
```

Kafka 설치 후 발행과 소비를 확인하려면 다음 명령을 실행합니다. 임시 토픽의 세 파티션마다 동기 복제본 3개가 준비되기를 기다리고, 보낸 메시지와 읽은 메시지를 대조한 뒤 토픽을 삭제합니다.

```bash
ansible-playbook -i inventories/onprem/hosts.yml playbooks/verify-kafka.yml -K
```

Redis VM은 Ubuntu 24.04를 기준으로 구성합니다. Redis 명령의 Vault 파일에는 문자열 변수 `redis_password`를 지정합니다. Spark와 FastAPI에도 같은 인증 정보를 전달합니다. Redis 피처의 압축 여부는 데이터를 쓰는 파이프라인에서 설정합니다.

공통 Redis 역할은 [공식 APT 서명 키](https://redis.io/docs/latest/operate/oss_and_stack/install/install-stack/apt/)를 `https://packages.redis.io/keys/deb`에서 받아 고정 SHA-256으로 확인합니다. 기존 키 경로와 패키지 버전, 인증·AOF 설정은 유지합니다.

Kafka의 `kafka_node_id`와 `kafka_cluster_id`는 데이터 디렉터리의 식별 정보입니다. 기존 클러스터를 재실행할 때 같은 값을 사용하고, 독립 AWS 클러스터를 만들 때는 별도의 클러스터 ID와 사설 주소를 지정합니다. 포트 9092·9093의 평문 통신 범위는 신뢰된 내부망으로 제한합니다. 토픽 자동 생성은 꺼져 있으므로 앱을 연결하기 전에 업무용 토픽을 생성합니다.

### 정제 토픽 보존 기간

운영 토픽 `rec_behavior_clean`을 생성하거나 다시 만들면 [보존 설정 플레이북](../../srcs/ansible/playbooks/kafka-clean-retention.yml)을 실행합니다. 토픽의 `retention.ms`를 30일(2,592,000,000ms)로 설정해 Redis 소비자가 중단 뒤 기존 위치에서 다시 읽을 수 있는 기간을 늘립니다. 브로커를 재시작할 필요가 없습니다.

`infra/srcs/ansible`에서 접속 가능한 브로커 한 대를 지정합니다. 먼저 각 브로커의 디스크 여유와 재생량을 확인합니다. 점검 모드에서 `changed=1`이면 두 번째 명령으로 적용합니다. 적용 후 값을 다시 조회하며 같은 명령을 반복하면 `changed=0`입니다.

```bash
ansible-playbook -i inventories/onprem/hosts.yml playbooks/kafka-clean-retention.yml --limit kafka-01 --check
ansible-playbook -i inventories/onprem/hosts.yml playbooks/kafka-clean-retention.yml --limit kafka-01
```

재생을 재개하기 전에는 소비자 그룹의 커밋 위치가 모든 파티션에서 현재 시작 위치와 끝 위치 사이인지 확인합니다. 보존 기간을 넘겼거나 그룹 커밋이 만료됐다면 복구 기록과 실제 반영 데이터를 대조한 뒤 재개 위치를 정합니다.

## Kubernetes 5대와 컨트롤 플레인의 Docker

| 대상 | 구성 |
|---|---|
| `control-plane` · `192.168.0.228` | Kubernetes 컨트롤 플레인, containerd, Docker Engine·CLI. 로컬 Docker 데몬 연결을 `sudo docker version`으로 확인합니다. |
| `k8s-01`~`k8s-04` · `192.168.0.229`~`.232` | containerd와 kubelet을 설치하고 컨트롤 플레인에 합류합니다. |

Ubuntu 24.04에서 Kubernetes `v1.36.7`과 Calico `v3.33.1`을 사용합니다. 다섯 노드의 kubelet은 `/run/containerd/containerd.sock`으로 파드를 실행합니다. Docker에서 만든 이미지를 워커에서 사용할 때는 워커가 접근하는 레지스트리에 게시합니다. 다섯 노드의 swap을 끄고 `/etc/fstab` 항목과 systemd swap 유닛의 재활성화를 막습니다. 기존 swap 파일은 보존합니다.

Kubernetes만 구성할 때는 아래 두 명령을 실행합니다. 게스트 호스트명은 `control-server`와 `k8s-server`, Kubernetes 노드 이름은 `control-plane`과 `k8s-01`~`k8s-04`입니다.

```bash
ansible-playbook -i inventories/onprem/hosts.yml playbooks/preflight.yml -K --limit 'controlplane:workers'
ansible-playbook -i inventories/onprem/hosts.yml playbooks/kubernetes.yml -K
```

기본 파드 대역은 `10.244.0.0/16`, Service 대역은 `10.96.0.0/12`입니다. 처음 실행하기 전에 LAN·VPN·연결 예정인 AWS VPC 대역과 대조합니다. `k8s_pod_cidr`, `k8s_service_cidr`로 기본값을 바꿀 수 있고, VM 인터페이스에 나타나지 않는 원격 대역은 `k8s_reserved_cidrs` 목록에 넣어 중복 검사에 포함합니다. Calico는 노드의 Kubernetes InternalIP를 사용하고 IPv4 VXLAN으로 연결합니다.

설치 중에는 APT 저장소, Calico 배포 파일과 컨테이너 레지스트리에 접근할 수 있어야 합니다. 설치용 NAT를 제거한 뒤 새 워커나 파드가 이미지를 내려받으려면 내부 레지스트리 또는 별도의 외부 접속 경로가 필요합니다. 이 플레이북은 방화벽 규칙을 배포하지 않습니다. 운영 시에는 Kubernetes API·kubelet과 Calico 노드 간 VXLAN(`UDP 4789`) 등 실제로 사용하는 경로를 허용합니다. [Kubernetes 포트](https://kubernetes.io/docs/reference/networking/ports-and-protocols/) · [Calico 네트워크 요구사항](https://docs.tigera.io/calico/latest/getting-started/kubernetes/requirements)

마지막 단계에서 Calico와 CoreDNS의 준비 상태, 인벤토리 노드 5대의 `Ready`·내부 IP·역할·containerd 사용 여부를 확인합니다. 워커마다 표시하는 `allocatable_cpu`와 `allocatable_memory`는 Kubernetes가 파드에 할당할 수 있는 총량입니다. 재실행할 때는 기존 클러스터의 이름·주소·버전·네트워크 대역을 확인한 뒤 이미 가입한 노드를 건너뜁니다. [플레이북](../../srcs/ansible/playbooks/kubernetes.yml)

노드 5대가 Ready이면 [쇼핑몰 배포](../kubernetes/serving.md)로 이어갑니다.

## 노드 장애 감지 설정 (#345)

**적용 전 확인** — [플레이북](../../srcs/ansible/playbooks/kubernetes-node-monitor.yml)은 [설계](../architecture/345-web-failover.md)에 따라 장애 판단을 15초에서 35초로 변경하고 확인 주기를 2초로 유지합니다. 배포 후 실제 플래그가 `--node-monitor-grace-period=35s`, `--node-monitor-period=2s`인지 확인합니다.

kubelet은 `nodeLeaseDurationSeconds: 20`으로 Lease를 약 5초마다 갱신하며 `nodeStatusUpdateFrequency`는 5초입니다. 노드 5대의 Lease 갱신과 Ready 상태를 확인합니다. 프론트·백엔드의 30초 퇴거 대기는 [각 Deployment](../kubernetes/serving.md)에서 관리합니다.

클러스터 구축 후 점검 시간에 전체 노드를 대상으로 실행합니다. 변경이 있는 kubelet을 한 대씩 재시작하고 실제 설정과 Ready 상태를 확인한 뒤, 컨트롤 플레인의 장애 판단 설정을 적용합니다. 기존 노드 가입과 데이터는 유지됩니다. 실행 전에 관리 WSL에서 다음 구문을 검사할 수 있습니다.

```bash
ansible-playbook -i inventories/onprem/hosts.yml playbooks/kubernetes-node-monitor.yml --syntax-check
ansible-playbook -i inventories/onprem/hosts.yml playbooks/kubernetes-node-monitor.yml -K
```

컨트롤 플레인 매니페스트의 첫 번째 롤백 사본은 `/etc/kubernetes/kube-controller-manager.before-node-monitor.yaml`에 저장됩니다. 롤백 또는 kubeadm 업그레이드 뒤에는 컨트롤 플레인 플래그와 다섯 노드의 실제 kubelet 설정을 다시 확인합니다. [측정 결과](../verification/worker-failover.md)
