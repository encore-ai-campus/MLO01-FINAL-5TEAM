# AWS 환경 실행 가이드

[PostgreSQL pgBackRest 백업과 #432 인계](pgbackrest.md)

[설계와 비용](design.md) · [CloudFront OAC 및 #432 공개키 게시](oidc.md) · [서비스별 IAM 및 #432 인계](identity.md) · [RustFS → S3 경로·권한 조사](s3-access.md) · [실행 스크립트](../../srcs/terraform/infra.sh) · [입력 예시](../../srcs/terraform/.env.example) · [#430](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/issues/430)

이 문서의 배포 명령은 승인된 AWS 시험 시간에 실행한다. 코드와 모의 검증은 실제 계정의 할당량·접속·요금·서비스 동작을 보장하지 않는다.

## Hybrid 학습 EC2 한 대

[Airflow 전원 제어와 #432 인계](hybrid-power.md) · `TF_VAR_hybrid_power`로 가동 상한과 전원 제어 주체를 지정한다. 배스천은 기본 공유이며 전용으로 지정할 때만 자동 중지한다. 아래 `--no-bastion` 예시는 별도 접속 경로가 있을 때 사용한다.

관리 PC의 WSL에서 `infra/srcs/terraform`으로 이동한다. [입력값](#2-실제-배포-전에-입력할-값) 중 AWS 프로필·계정, VPC 대역, 가용영역, AMI, 키 페어를 준비한다. Hybrid는 별도 `setup` 없이 시작할 수 있다. 모드를 생략하면 Cloud가 선택되므로 매번 `--mode hybrid`를 지정한다.

**생성 없이 확인**

~~~bash
bash infra.sh doctor --mode hybrid --no-bastion
bash infra.sh up --mode hybrid --no-bastion --preview
~~~

**실제 생성** · 단계별 Terraform 계획과 계정을 확인하고 승인한다.

~~~bash
bash infra.sh up --mode hybrid --no-bastion
~~~

- 기존 공통 네트워크가 있으면 재사용한다. 처음 실행하면 VPC, 서브넷, NAT Gateway, NAT용 EIP와 배스천 고정 EIP를 생성한다. 배스천 고정 주소는 `--no-bastion`에도 예약된다. network 삭제 시 새로 만든 EIP만 반환한다. NAT Gateway와 공인 IPv4에는 비용이 발생한다.
- 학습 서버는 프라이빗 서브넷의 `m5a.xlarge` 한 대와 30 GiB 루트 EBS를 쓴다. Cloud 서비스, OIDC, 데이터 버킷을 만들지 않는다. 공통 network의 S3 Gateway Endpoint는 S3로 가는 경로만 제공한다.
- `--no-bastion`은 새 배스천과 Ansible 인벤토리 생성을 생략한다. 별도 관리 경로가 없으면 PC에서 프라이빗 EC2로 직접 SSH 접속할 수 없다. 배스천이 필요하면 `TF_VAR_admin_cidr`에 관리자의 공인 IPv4 /32를 설정하고 `--no-bastion`을 뺀다. 온프레미스 RustFS와 MLflow 연결은 별도 사설 경로와 방화벽 설정이 필요하다.

**종료** · 필요한 결과를 먼저 내보낸다. 기본 종료 후에도 30 GiB 루트 EBS가 남아 과금된다. [EBS 별도 정리](#5-종료와-비용-정리)를 확인한다.

~~~bash
bash infra.sh down --mode hybrid --preview
bash infra.sh down --mode hybrid
~~~

## 로컬 상태 관리

한 PC에서 같은 워크트리를 계속 사용한다. 모든 경로는 `infra/srcs/terraform` 기준이다. Terraform 상태 저장에 S3를 사용하지 않는다. Cloud 모드의 애플리케이션 데이터와 OIDC 공개 문서는 계속 S3를 쓴다.

| Git 제외 경로 | 용도 |
| --- | --- |
| `states/account_id` | 로컬 상태를 관리하는 AWS 계정 확인 |
| `states/<스택>/terraform.tfstate` | network, bastion, hybrid, cloud, storage, oidc, identity 각각의 리소스와 출력 |
| `states/trials/<모드>.json` | 통합 실행이 생성한 스택의 상태 파일 SHA-256. 독립 생성 리소스와 시험용 리소스를 구분한다. |
| `states/retained-ebs.json` | 종료 전 식별한 루트·CSI 볼륨 ID, 생성 시각, 계정, 리전과 원래 EC2. 디스크 별도 삭제 시 필요한 로컬 기록이다. |

- Cloud와 Hybrid는 같은 `states/network/terraform.tfstate`와 `states/bastion/terraform.tfstate`를 참조한다. 다른 체크아웃에서는 이 파일들이 보이지 않는다.
- 상태 파일에는 민감한 정보가 포함될 수 있다. Git에 커밋하거나 메신저에 첨부하지 않는다. 변경이 끝나고 실행 중인 명령이 없을 때 `states/` 전체를 암호화된 보관 위치에 백업한다. 특히 워크트리를 지우거나 PC를 교체하기 전에 확인한다.
- 관리 계정 불일치, 계정 기록 누락, 상태 잠금, 백업만 남은 상태는 먼저 원인을 확인한다. 파일이 사라졌다면 새로 `up`을 실행하지 않는다. 백업에서 같은 시점의 `states/` 전체를 복원하고 계정과 실제 리소스를 대조한다. 백업이 없으면 기존 리소스의 상태 복구를 먼저 진행한다.
- 이전 환경에서 원격 상태를 사용했다면 별도 이전이 필요하다. 이 스크립트는 기존 버킷과 리소스를 자동으로 가져오지 않는다.

## doctor

관리 WSL의 `infra/srcs/terraform`에서 실행한다. Linux x86_64 워크트리 전용 설치 위치는 Git 제외 경로 `.cache/linux-amd64/terraform`이다. 래퍼가 이 바이너리를 우선 사용한다. 직접 실행할 때는 `export PATH="$PWD/.cache/linux-amd64:$PATH"`를 쓴다. Linux 공급자와 초기화 데이터는 각각 `.cache/linux-providers`, `.cache/linux-data/<mode>`에 둔다. WSL에서 공급자 소켓을 열려면 Unix 소켓을 지원하는 임시 디렉터리가 필요하다.

~~~bash
bash infra.sh doctor                 # cloud
bash infra.sh doctor --suggest       # 미지정 AMI 후보와 키 페어 이름 표시
bash infra.sh doctor --mode bastion
bash infra.sh doctor --mode hybrid --no-bastion
bash infra.sh doctor --mode storage
~~~

network, oidc, identity도 같은 방식이다. doctor는 .env를 셸로 실행하지 않고 리터럴 대입만 읽는다. 이미 export한 값이 우선한다. 독립 명령은 아래 절차대로 환경변수를 내보낸다. 후보는 저장하지 않는다. 관리자 IP는 로컬에서 공인 IPv4 /32 형식만 확인한다. 후보 출력에는 계정의 키 페어 이름이 포함되므로 공유 전에 가린다.

STS 계정 일치 후 서울 리전에서 조회한다. Terraform 초기화와 배포 명령은 수행하지 않는다. FAIL은 입력 오류나 누락 등으로 종료 코드 1, DENIED 또는 UNKNOWN만 남으면 2, 나머지는 0이다. WARN은 별도 검토한다. storage의 데이터 버킷 검사에서 404는 경고이며 이름을 확보했다는 의미는 없다. 403이면 소유 목록까지 대조한다.

Cloud의 IAM 시뮬레이션은 선행 인프라와 OIDC를 포함한 대표 작업만 검사한다. 실제 리소스별 허용 여부와 배포 성공은 보장하지 않는다. CPU는 현재 실행·대기 중인 Standard 인스턴스 CPU 옵션과 미사용 예약을 포함한 신규 생성 기준 추정치다. 기존 인프라 재사용, 조정된 CPU 옵션, 실제 AZ 재고는 별도 확인한다. 배스천은 별도 모드로 점검한다.

## Cloud 저사양 배포 시험

기존 사양으로 새로 만들 때는 `--size`를 생략한다. 배포 절차만 시험할 때는 Cloud의 `doctor`와 `up`에 각각 `--size small`을 붙인다. 명령을 재시도할 때도 옵션을 붙인다.

~~~bash
# AWS 조회와 순서 확인
bash infra.sh doctor --mode cloud --size small
bash infra.sh up --mode cloud --size small --preview

# 승인된 시간에만 생성한다. Ansible 배포는 별도다.
bash infra.sh up --mode cloud --size small

# 백업과 PVC를 확인하고 삭제 대상을 검토한 뒤 종료한다.
bash infra.sh down --mode cloud --preview
bash infra.sh down --mode cloud
~~~

[시험 사양](../../srcs/terraform/environments/cloud/small.json)은 컨트롤 플레인 1대, 워커 4대, PostgreSQL 01과 Redis가 함께 쓰는 1대에 `t3a.medium`을 쓴다. PostgreSQL 복제본 2대와 Kafka 3대는 `t3a.small`이다. 배스천은 기존 `t3a.micro` 1대다. [기본 사양과 EBS 용량](design.md)은 유지한다. 기본 비용표는 저사양 시험 비용을 계산하지 않는다.

- `--size small`은 실행 중인 명령에서만 `TF_VAR_sizes`보다 우선한다. `.env`와 셸에 저장하지 않는다. 옵션을 뺀 다음 생성에는 기존 사용자 설정이 있으면 그 값을 쓰고, 없으면 Terraform 기본값을 쓴다.
- 기존 Cloud의 EC2 유형과 요청한 사양이 다르면 `up`이 중단된다. 현재 서버를 유지할 때는 생성 때와 같은 사양을 지정한다. 시험을 마치고 기본 사양으로 돌아갈 때는 시험 환경을 종료한 뒤 `bash infra.sh up --mode cloud`로 새로 만든다.
- `setup`, `down`, Hybrid에는 이 옵션을 붙이지 않는다. 아래 [반복 시험 환경](#반복-시험-환경)의 S3·OIDC·IAM 보존 규칙은 동일하다.

## 반복 시험 환경

`infra/srcs/terraform`에서 실행한다. setup, up, down은 doctor와 같이 .env의 리터럴을 읽고 이미 export된 값을 우선한다. 독립 명령은 아래 기존 절차대로 환경변수를 내보낸다. 프로필과 계정이 일치해야 한다.

**변경 없이 순서 확인**

~~~bash
bash infra.sh setup --preview
bash infra.sh up --preview
bash infra.sh up --mode hybrid --no-bastion --preview
bash infra.sh down --mode cloud --preview
~~~

`--preview`는 작업 순서와 보존 대상을 보여준다. Terraform 리소스별 변경 내역은 실제 단계마다 확인한다. 현재 워크트리의 로컬 상태와 기존 리소스의 소유 기록을 기준으로 확인한다.

**실행은 승인된 시험 시간에만**

| 명령 | 범위 |
| --- | --- |
| `bash infra.sh setup` | Cloud용 storage에 앱 데이터·pgBackRest 전용 버킷을 각각 준비 → 전용 oidc 배포 → 앱 버킷 OAC 연결. `setup --mode hybrid`는 로컬 계정 설정만 준비한다. |
| `bash infra.sh up` | Cloud 기본. 영구 인증 인프라 확인 → network → bastion → cloud → inventory 및 검토용 YAML 생성 |
| `bash infra.sh up --mode hybrid` | network → bastion → hybrid 학습 EC2와 inventory. TF_VAR_onprem 지정 시 경로 포함. Cloud와 데이터 S3는 생성하지 않는다. |
| `bash infra.sh up --no-bastion` | 배스천과 inventory 생성을 생략한다. Hybrid에도 사용 가능하다. 새 배스천을 포함하려면 TF_VAR_admin_cidr에 관리자 공인 IPv4 /32가 필요하다. |
| `bash infra.sh setup --identity` | #432 공개 문서 게시 후 Provider와 서비스 Role을 최초 생성한다. 이후 재사용한다. Cloud up에도 --identity를 지정할 수 있다. |
| `bash infra.sh down` 또는 `bash infra.sh down --mode hybrid` | 시험용 서버 및 서비스 배포 → 미사용 배스천 → 미사용 네트워크. EBS와 인증 인프라, 버킷을 유지한다. |

Cloud Web Identity 설정은 로컬 파일로 생성한다. Ansible 플레이북과 kubectl 배포는 자동 실행하지 않는다. [OIDC](oidc.md), [IAM과 9100 수집 경로](identity.md) 인계를 따른다. Hybrid와 Cloud는 별도 명령으로 관리한다. 기존 network, bastion, 관리 중인 storage는 재사용한다. 독립 Cloud/Hybrid 또는 storage 상태가 없는 외부 데이터 버킷을 임의로 인수하지 않는다.

**종료와 복구**

- 동일 워크트리의 Linux flock과 Terraform의 로컬 상태 잠금을 사용한다. 다른 PC나 다른 체크아웃에는 잠금이 공유되지 않는다.
- 상태 파일의 SHA-256과 시험 소유 기록을 비교한다. 기록이 없으면 소유권을 추정하지 않는다. 영구 스택과 데이터 버킷은 유지한다.
- 실행 중단 후 상태와 기록이 일치하면 같은 up으로 누락된 단계부터 이어간다. 일부만 생성된 상태, 기록 유실, 외부 변경, 잠금 오류는 독립 명령과 실제 AWS를 먼저 대조한다. 기록을 직접 고쳐 삭제를 강제하지 않는다.
- down은 대상과 잔여 과금 가능 항목을 먼저 보여준다. 백업과 PVC 정리를 확인한 뒤 down-cloud 또는 down-hybrid, 각 스택 이름과 Terraform 승인을 차례로 입력한다. 다른 모드가 남으면 공유 네트워크와 배스천이 유지될 수 있다. 다른 모드 종료 후 최초 생성 모드에서 down --preview를 다시 확인한다.
- 이 워크트리의 WSL은 9p 파일시스템이다. [Linux 실행기](../../srcs/terraform/scripts/linux-tf.sh)가 unshare로 프로세스 전용 마운트를 만들고 `.cache/s`에 임시 메모리 파일시스템을 연결한다. 소켓은 명령 종료와 함께 사라진다. 호스트 sudo나 영구 마운트가 필요 없다. util-linux의 unshare, setpriv, mount, flock과 사용자 네임스페이스가 필요하다.

## 1. 계정 없이 검사하기

관리 WSL에서 Bash, Terraform 1.11 이상 2 미만, Python 3.12, PyYAML 6.0.3, kubectl의 Kustomize를 사용한다. 최초 초기화는 AWS Provider 설치를 위해 Registry 연결이 필요하다. 아래 예시는 Linux Terraform이 `.cache/linux-amd64/`에 설치된 WSL 기준이다. 테스트는 운영 중인 작업 폴더와 분리한 깨끗한 체크아웃에서 실행한다.

~~~bash
cd infra/srcs/terraform
export PATH="$PWD/.cache/linux-amd64:$PATH"
terraform fmt -check -recursive
bash test.sh
python3 -B -m unittest discover
for mode in network storage bastion hybrid cloud oidc identity; do
  bash infra.sh validate --mode "$mode" || exit 1
  bash scripts/linux-tf.sh "$mode" test || exit 1
done
~~~

`test.sh`는 임시 가짜 Terraform·AWS CLI만 사용한다. Terraform 테스트는 AWS 모의 공급자로 계획을 계산한다. 실제 클러스터에 적용하는 단계는 없다.

## 2. 실제 배포 전에 입력할 값

[.env.example](../../srcs/terraform/.env.example)을 같은 폴더의 Git 제외 파일 `.env`에 복사하고 값을 교체한다. 계정 인증은 기존 AWS CLI 프로필을 사용한다. 비밀 키·세션 토큰·개인키를 소스에 저장하지 않는다. 환경을 바꿀 때는 깨끗한 셸을 사용한다.

| 입력 | 결정할 내용 |
|---|---|
| AWS_PROFILE, TF_VAR_account_id | 서울 리전 계정과 권한. AWS CLI v2로 계정 일치를 확인한다. |
| TF_VAR_vpc_cidr, TF_VAR_az | 온프레미스·Calico Pod·Service 대역과 겹치지 않는 사설 /16, 기본 서울 A. 해당 AZ에서 배치도 인스턴스 타입과 할당량을 확인한다. |
| TF_VAR_ami_id, TF_VAR_key_name | 서울 Ubuntu 24.04 x86_64 AMI, 등록된 키 페어 이름. 관리 PC의 SSH agent에 일치하는 키를 로드한다. |
| TF_VAR_bastion_eip_allocation_id | 선택. 서울 리전의 기존 미연결 EIP 할당 ID를 지정하면 network 삭제 후에도 유지한다. |
| TF_VAR_hybrid_power | [하이브리드 IAM·가동 시간 상한](hybrid-power.md). 미설정 시 비활성화. |
| TF_VAR_admin_cidr | 배스천을 생성할 때 관리자의 공인 IPv4 /32만 허용한다. |
| TF_VAR_data_bucket | Cloud 통합 실행에 필요한 전용 S3 이름. Hybrid에서는 생략한다. oidc 출력에서 identity에 전달한다. |
| TF_VAR_identity_services, TF_VAR_identity_scope | identity 전용 서비스 목록과 승인된 실행·모델 범위. [입력 예시](../../srcs/terraform/.env.example)를 참고한다. |
| TF_VAR_onprem | 선택 사항. 기존 Transit Gateway의 VPC 연결과 복귀 경로가 있을 때만 대상 CIDR, 게이트웨이 ID, TCP 포트를 전달한다. |
| CLOUD_FRONTEND_IMAGE | Cloud up 및 render 필수. GitOps에서 승인한 Django 이미지 전체 주소 `seonghyeonjo2/final-project:web-sha-<커밋 7~40자리>@sha256:<소문자 16진수 64자리>`를 #432와 동일하게 사용한다. |
| CLOUD_LIVE_RUN_ID | 실시간 이벤트 발행자와 같은 실행 ID. 생략하면 IAM 연동 후 identity_scope.run을 사용한다. [Kafka 토픽 및 배포 조건](identity.md#live-decision) |
| CLOUD_DAILY_IMAGE | 일 마감 Airflow 태스크용 승인된 CI 이미지와 SHA256 다이제스트. 미입력 시 일 마감 태스크 릴리스 제외. |

~~~bash
set -a
source .env
set +a
aws sts get-caller-identity --query Account --output text
~~~

기본 workspace를 사용한다. 독립 명령과 통합 명령은 같은 [로컬 상태](#로컬-상태-관리)를 사용하므로 한 번에 하나씩 실행한다.

## 3. 생성 순서

아래는 독립 명령으로 개별 스택을 관리하는 절차다. 통합 명령으로 시험 환경을 만들려면 [Hybrid 학습 EC2 한 대](#hybrid-학습-ec2-한-대) 또는 [반복 시험 환경](#반복-시험-환경)을 따른다.

### Cloud

아래는 관리형 storage와 PostgreSQL 백업을 포함하는 독립 실행 예다. 이미 통합 명령을 사용해 만든 시험 환경에는 독립 apply를 섞지 않는다.

~~~bash
bash infra.sh plan --mode storage
bash infra.sh apply --mode storage
bash infra.sh plan --mode network
bash infra.sh apply --mode network
bash infra.sh plan
bash infra.sh apply
bash infra.sh output
bash infra.sh render
~~~

`cloud`가 기본이다. 매 명령은 대상 환경을 초기화한다. 생성 전 diff와 계정을 확인한다. 네트워크가 없으면 먼저 준비한다. 관리형 storage를 생략한 독립 실행에서는 PostgreSQL 전용 프로필도 생략된다. Terraform은 VM과 진입 경로를 준비한다. 아직 앱이 배포되지 않은 단계에서는 NLB가 정상 대상으로 표시되지 않는다.

### Prometheus gp3 5 GiB

Cloud는 `django`와 `copy-static`에 같은 이미지를 지정한다. 입력이 없거나 형식이 틀리면 생성을 중단한다. GitOps 승인 여부와 실제 레지스트리 digest는 자동 조회하지 않는다. 독립 `render` 실행 전에는 위 절차대로 변수를 export한다. #432에는 성공한 이번 실행의 출력 디렉터리만 전달한다.

`render`의 `prometheus-storage.yaml`에는 비기본 StorageClass와 kube-system/prometheus-data PVC만 포함한다. EC2 기반 클러스터에 EBS CSI 드라이버와 볼륨 생성·연결 IAM 권한을 별도로 준비한다. 기존 PVC가 있다면 클래스 변경을 강제하지 말고 백업과 이관을 먼저 검토한다. 온프레미스 주소가 든 기본 수집 설정은 배포하지 않는다. 클라우드 대상에 맞춘 Prometheus가 이 PVC를 사용해야 gp3가 생성된다. 배치 후 PVC Bound와 암호화 여부를 확인한다.

### 선택적으로 S3 연결

Cloud 워커에 공통 S3 프로필을 부여하지 않는다. [서비스별 IAM과 #432 연동](identity.md)에 따라 관리형 storage, 전용 oidc, 공개키 게시 및 identity 적용을 마친 뒤 선택한 서비스의 Web Identity 파일을 생성한다. 버킷만 지정해서는 S3 업무 파일이 생성되지 않는다.

독립 실행에서 기존 앱 버킷만 연결할 때는 TF_VAR_data_bucket을 설정한다. [pgBackRest 백업](pgbackrest.md)까지 연결하려면 Cloud 생성 전에 관리형 storage를 준비한다. 백업 버킷은 앱 버킷 및 OIDC 공개 경로와 분리되어 있다. 아래 명령은 독립 실행 전용이다.

~~~bash
bash infra.sh plan --mode storage
bash infra.sh apply --mode storage
bash infra.sh plan
bash infra.sh apply
bash infra.sh render
~~~

`generated/cloud-*/`에 실행별 검토용 YAML이 생긴다. 버킷이나 identity가 없으면 frontend, CloudFront 호스트 설정과 Prometheus 스토리지만 만든다. 연결 후에는 [선택한 서비스의 SA·워크로드와 CSI 패치](identity.md)를 만든다. 전체 디렉터리를 한 번에 적용하지 않는다. 승인된 이미지, DB·Redis·Kafka 접속 정보, 클라우드용 Secret, Spark Operator·RBAC, 공유 PVC, 모델 및 입력 데이터가 별도로 필요하다. 기존 클러스터의 Secret이나 RustFS 주소를 복사하지 않는다. SparkApplication의 suspend는 유지한다. GitOps에서 온프레미스 기본 설정으로 덮어쓰지 않도록 환경을 구분한다.

### OIDC 공개 경로

[전용 OIDC 배포와 #432 인계](oidc.md)를 따른다. 독립 실행 순서는 storage → oidc → storage --oidc attach → 공개 문서 게시 및 검증 → identity다. 서비스용 cloud와 별도 수명 주기로 관리한다.

### Cloud 진입 Envoy 연동 (#432)

`render`는 독립 Envoy Deployment와 ConfigMap을 생성하지 않는다. 먼저 frontend-headless와 프론트 파드를 준비하고 #432에서 같은 네임스페이스에 `app: frontend-envoy` 파드를 여러 워커에 분산 배치한다. 8080에서 수신하고 frontend-headless:8080으로 전달하는지 확인한 뒤 frontend-nodeport를 적용한다. Envoy가 준비되기 전에 selector를 전환하면 서비스에 준비된 엔드포인트가 없어 요청이 끊긴다. Host와 CloudFront-Forwarded-Proto 헤더가 프론트까지 전달되는지도 확인한다.

### Cloud NFS 공유 스토리지 연동 (#432)

[Cloud 보안 그룹](../../srcs/terraform/environments/cloud/security.tf)에서 워커 4대가 `k8s-01`의 사설 주소로 NFSv4.1 연결을 시작할 수 있게 한다. [EC2 구성](../../srcs/terraform/environments/cloud/main.tf)은 `k8s-01`의 기존 사설·워커 보안 그룹을 유지하고 이 노드에만 `mlo430-cloud-nfs`를 추가한다.

| 규칙을 적용할 보안 그룹 | 방향 | 상대 보안 그룹 | 목적지 포트 |
| --- | --- | --- | --- |
| `mlo430-cloud-workers` | 송신 | `mlo430-cloud-nfs` | TCP 2049 |
| `mlo430-cloud-nfs` | 수신 | `mlo430-cloud-workers` | TCP 2049 |

Terraform은 보안 그룹 ID로 대상을 지정한다. #432는 최신 Cloud 인벤토리의 `k8s-01` 사설 주소를 사용한다. IP를 별도로 입력하거나 기존 인벤토리 형식을 변경할 필요가 없다.

1. #432에서 `cloud.yml` 완료 후 Airflow·Spark 배포 전에 `cloud-storage.yml`을 실행한다. `--tags contract`와 `--tags preflight`로 사전 점검한 뒤 기본 실행과 `--tags verify`로 워커 4대의 마운트 및 읽기·쓰기를 확인한다.
2. `airflow-shared`와 `delta-state` 두 PV·PVC 쌍의 `Bound` 상태와 루트 디스크 여유 공간을 확인한다. 두 공유 경로는 `k8s-01`의 기존 50 GiB 루트 EBS를 OS와 함께 사용한다.
3. **Cloud 종료 전 필요한 공유 파일을 내보낸다.** `k8s-01`이 중단되면 두 공유 경로 모두 영향을 받는다. 기본 종료 후 루트 EBS는 남지만 새 EC2에 자동 연결되지 않는다.

### 배스천 및 인벤토리

~~~bash
bash infra.sh plan --mode bastion
bash infra.sh apply --mode bastion
bash infra.sh inventory
ansible-inventory -i ../ansible/inventories/cloud/hosts.generated.json --graph
~~~

`inventory`는 배스천이 실행 중일 때 사용한다. SSH ProxyJump, 사설 주소, 역할별 그룹, CPU·메모리 기대값 및 노드 이름을 Git 제외 파일로 만든다. 배스천 교체 시 동일한 EIP여도 인벤토리를 다시 생성하고 호스트 키를 신뢰할 수 있는 경로로 확인한다. Kafka ID는 서브넷에서 파생하며 복구 시 이전 CLOUD_KAFKA_CLUSTER_ID를 유지한다. 기존 onprem 통합 플레이북에는 현장 전용 가정이 있으므로 그대로 실행하지 않는다. [환경별 플레이북](../infra-layout.md)을 검토한다.

### 하이브리드

독립 명령은 network 적용 후 실행한다. 배스천을 생략했다면 inventory 명령도 생략한다.

~~~bash
bash infra.sh plan --mode hybrid
bash infra.sh apply --mode hybrid
# 배스천이 있을 때만 실행
bash infra.sh inventory --mode hybrid
~~~

내부망 정보가 없으면 학습 EC2까지만 준비된다. 배스천은 SSH 전용이다. 내부망 연결 방식 확정 후 경로와 방화벽, RustFS 읽기·쓰기와 MLflow 등록을 각각 확인한다. cloud의 S3 설정은 hybrid에 전달하지 않는다.

## 4. 실제 운영에서 남은 검증

- [ ] 인스턴스별 SSH, 호스트명, 메모리 및 디스크 여유를 확인한다. 특히 PG01과 Redis의 동시 부하 및 복제본 메모리를 검사한다.
- [ ] CloudFront 도메인으로 HTTP 301·307, HTTPS HSTS, Django 로그인·CSRF·장바구니, 사용자 간 응답 분리 및 정적 캐시를 확인한다.
- [ ] NodePort 30080에서 로컬 진입 Envoy를 통해 /static/storefront.css가 HTTP 200을 반환하는 워커만 NLB 정상 대상으로 표시되는지 확인한다. 워커 장애와 파드 재배치 시 신규 연결 복구 시간을 측정한다. 이전 Cloudflared Envoy의 요청 단위 재시도와 동등하다고 가정하지 않는다.
- [ ] IAM 역할 기반 S3 모델 로딩·게시, MLflow 등록, Delta 기록 및 체크포인트 재시작을 시험한다. 온프레미스 저장소에 접근하지 않는지 확인한다.
- [ ] 배스천 삭제·재생성 중 cloud와 hybrid 통신을 확인한다. 변경 없는 재계획과 환경별 재구축을 검증한다.

## 5. 종료와 비용 정리

**기본 `down`은 EC2를 종료하고 EBS를 보존한다.** 서비스용 CloudFront는 Cloud와 함께 내려간다. OIDC 전용 CloudFront와 IAM, 앱·백업 S3는 남는다. 보존된 EBS는 계속 과금되고 다음 `up`은 새 루트 디스크를 사용한다. 데이터와 복구 절차는 따로 검증한다.

1. Prometheus·Grafana를 쓴다면 **Pod가 실행 중일 때** `bash infra.sh record-ebs`로 현재 Cloud 워커에 연결된 CSI 볼륨을 기록한다. 종료할 때도 연결된 볼륨을 자동으로 확인한다. 기록 전에 분리된 볼륨은 추정해서 지우지 않는다. 기존 `cloud-gp3`는 회수 정책이 `Delete`이므로 보존할 PVC를 직접 삭제하지 않는다.
2. 종료 전 필요한 데이터를 백업하고 쓰기 작업을 중단한다. 기존 EC2에 자동 삭제가 켜진 디스크가 있으면 실행기가 중단된다. 해당 연결에서 `Delete on termination`을 끄고 다시 확인한다.
3. 아래 명령으로 대상을 미리 본다. 실행할 때만 `--preview`를 빼고 단계별 계획을 확인한다. 선택 삭제는 `down`과 `destroy` 모두 지원한다.

| 미리보기 | 실제 실행 범위 |
|---|---|
| `bash infra.sh down --preview` | Cloud 시험만 종료하고 EBS 유지. Hybrid는 `--mode hybrid` 추가 |
| `bash infra.sh down --mode cloud-all --preview` | 이번 Cloud 시험과 해당 디스크만 정리. 공유 네트워크·배스천과 공용 인증·버킷, 이전 시험 디스크는 유지 |
| `bash infra.sh down --mode ebs --preview` | Cloud·Hybrid·배스천을 통틀어 기록된 EBS 정리. 원본 EC2가 남았거나 연결된 디스크가 있으면 중단 |
| `bash infra.sh down --mode iam --preview` | 서비스 역할·정책·IAM OIDC Provider 정리. `identity`와 동일 |
| `bash infra.sh down --mode oidc --preview` | 앱 버킷의 OAC 읽기 허용 제거 후 OIDC 전용 CloudFront·OAC 등 정리 |
| `bash infra.sh down --mode s3 --preview` | 앱 데이터·이전 버전과 PostgreSQL 백업·WAL을 포함한 관리 버킷 영구 삭제. `storage`와 동일 |
| `bash infra.sh down --mode all --preview` | **이 워크트리의 독립 스택까지 포함**. Cloud → Hybrid → 배스천 → 네트워크 → 기록된 EBS → IAM → OIDC → S3 |

선택 삭제는 사용 중인 의존 대상이 있으면 중단한다. Cloud를 먼저 종료하고 IAM → OIDC → S3 순서를 따른다. [삭제 실행기](../../srcs/terraform/scripts/retire_stack.py)는 임시 폴더에서 기존 로컬 백엔드를 사용한다. 일반 설정의 삭제 보호는 유지한다. S3는 버킷 이름 입력 후 데이터 삭제 허용 변경과 삭제 계획을 따로 검토한다. 허용 변경 뒤 취소했다면 `plan --mode storage`에서 `force_destroy = false` 복귀를 확인하고 일반 설정을 적용한다. 중간에 실패하면 남은 상태를 확인하고 다시 미리 본다.

**독립적으로 생성한 시험 스택**은 아래에서 해당 명령만 선택한다. 이때도 EBS는 남는다.

~~~bash
bash infra.sh destroy --mode bastion
bash infra.sh destroy --mode hybrid
# 이전 시험 공개키 회수는 #432와 확인. identity, oidc, storage와 OAC를 유지한다.
bash infra.sh destroy --mode cloud
bash infra.sh destroy --mode network
~~~

공통 network는 의존하는 스택에 관리 대상 리소스가 남았거나 로컬 상태가 잠겼거나 손상된 경우 삭제를 중단한다. 별도 수동 리소스 및 연결도 확인한다. CloudFront 배포 비활성화와 VPC Origin ENI 해제에는 시간이 걸릴 수 있다. 실패 시 실제 상태와 diff를 다시 확인한다. 강제로 State를 제거하지 않는다.

**network를 남기면 NAT Gateway와 공인 IPv4가 계속 과금된다.** EC2·EBS·NLB·NAT·EIP·CloudFront의 잔여 리소스와 S3 보유량을 확인한다. 외부 생성 리소스, 스냅샷, 기록되지 않은 볼륨, 로컬 상태 파일은 전체 삭제에 포함되지 않는다.
