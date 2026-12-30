# AWS 인프라 코드 경로

[입력과 실행](../../terraform/README.md) · [구성과 비용](../../terraform/design.md)

| 항목 | 내용 |
| --- | --- |
| 경로 | [infra.sh](../../../srcs/terraform/infra.sh) |
| 시그니처 | `infra.sh::initialize`, `infra.sh::tf`, `infra.sh::guard_dependents`, `infra.sh::storage_binding`, `infra.sh::verify_issuer`, `infra.sh::die` |
| 파라미터 | 명령, 선택적 --mode, [.env.example](../../../srcs/terraform/.env.example)의 환경 변수 |
| 호출 | verify_issuer는 [공개 문서 검사기](../../../srcs/terraform/scripts/verify_oidc.py)에 oidc 출력과 storage 연결을 전달한다. doctor는 [doctor.py](../../../srcs/terraform/scripts/doctor.py)에서 도구와 계정 설정을 확인하고 AWS CLI 조회만 수행한다. --suggest는 AMI와 키 페어 후보를 표시한다. initialize가 tf를 통해 관리 단위별 init을 실행한다. guard_dependents는 로컬 상태와 잠금을 확인하고 의존 스택이 남아 있으면 삭제를 막는다. storage_binding은 storage의 OAC 연결 출력을 읽어 재실행 시 유지한다. die는 입력 오류와 삭제 차단을 처리한다. |
| 기능 | cloud를 기본값으로 선택하고 관리 단위별 로컬 상태, network 출력 연결 및 삭제 확인을 처리한다. |

| 변경 대상 | 진입점과 호출 |
|---|---|
| State 보호 | [local_state.py](../../../srcs/terraform/scripts/local_state.py)에서 로컬 계정 기록, 사용 중인 하위 리소스, 잠금과 상태 손실 징후를 확인한다. [저장 및 복구 경로](../../terraform/README.md#로컬-상태-관리) |
| 공통 VPC | [network](../../../srcs/terraform/environments/network/main.tf) → [network 모듈](../../../srcs/terraform/modules/network/main.tf), [그룹](../../../srcs/terraform/modules/security-groups/main.tf), [규칙](../../../srcs/terraform/modules/security-rules/main.tf). network 출력은 cloud·hybrid·bastion의 입력이다. |
| 하이브리드 전원 | [hybrid](../../../srcs/terraform/environments/hybrid/power.tf)와 [전용 배스천](../../../srcs/terraform/environments/bastion/power.tf) → [IAM](../../../srcs/terraform/modules/power/main.tf), [EventBridge·Lambda](../../../srcs/terraform/modules/power/guard.tf), [가동 시간 검사](../../../srcs/terraform/modules/power/watchdog.py). [실행 전 검사 및 ZIP 생성](../../../srcs/terraform/scripts/power.py) · [#432·Airflow 연동](../../terraform/hybrid-power.md) |
| 관리 접속 | [bastion](../../../srcs/terraform/environments/bastion/main.tf) → [배스천 EC2](../../../srcs/terraform/modules/bastion/main.tf)가 network의 고정 EIP를 연결한다. |
| 학습 | [hybrid](../../../srcs/terraform/environments/hybrid/main.tf) → [공통 EC2](../../../srcs/terraform/modules/compute/main.tf)와 선택형 TGW 경로 |
| 워커와 서비스 | [cloud](../../../srcs/terraform/environments/cloud/main.tf) → [노드 규격](../../../srcs/terraform/environments/cloud/inputs.tf), [서비스 포트](../../../srcs/terraform/environments/cloud/security.tf), [NLB](../../../srcs/terraform/modules/nlb/main.tf), [CloudFront](../../../srcs/terraform/modules/cloudfront/main.tf) |
| S3 | [storage](../../../srcs/terraform/environments/storage/main.tf)는 버킷을 보호한다. [OIDC 출력](../../../srcs/terraform/environments/oidc/main.tf)은 데이터 버킷과 도메인을 identity에 전달한다. |
| CloudFront OAC | [OIDC Origin과 출력](../../../srcs/terraform/environments/oidc/main.tf), [서비스 배포](../../../srcs/terraform/modules/cloudfront/main.tf), [storage 단독 정책](../../../srcs/terraform/environments/storage/main.tf), [연결 및 키 교체](../../terraform/oidc.md) |
| IAM | [identity](../../../srcs/terraform/environments/identity/main.tf)가 [서비스별 경로](../../../srcs/terraform/environments/identity/grants.tf)와 [정책](../../../srcs/terraform/environments/identity/policies.tf)을 결합해 service_accounts를 출력한다. [#432 인계](../../terraform/identity.md) |
| Ansible | [inventory.py](../../../srcs/terraform/scripts/inventory.py)의 inventory가 instances와 bastion 출력을 읽어 hosts.generated.json을 만든다. |
| Kubernetes | [render.py](../../../srcs/terraform/scripts/render.py)의 render가 [frontend Overlay](../../../srcs/kubernetes/overlays/cloud/frontend/kustomization.yaml), [Prometheus gp3](../../../srcs/kubernetes/overlays/cloud/prometheus-storage.yaml)와 선택형 S3 설정을 실행별 폴더에 생성한다. |
| 반복 시험 | [trial.py](../../../srcs/terraform/scripts/trial.py)에서 setup, up, down 및 --preview를 관리한다. 시험 소유권은 `states/trials/<모드>.json`과 상태 파일의 SHA-256으로 대조한다. [Linux 실행기](../../../srcs/terraform/scripts/linux-tf.sh)는 WSL의 Provider 소켓을 분리한다. [모의 검증](../../../srcs/terraform/test_trial.py) |
| 검증 | [CLI](../../../srcs/terraform/test.sh), [매니페스트와 인벤토리](../../../srcs/terraform/test_cloud.py), [진입점 모의 검증](../../../srcs/terraform/environments/cloud/tests/edge.tftest.hcl) |
