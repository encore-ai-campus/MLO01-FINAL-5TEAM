# #430 → #432 · 고정 OIDC 발급자와 클러스터 교체

## #432 이슈에 붙여넣을 내용

> Cloud 시험마다 서비스용 CloudFront와 Kubernetes는 교체됩니다. OIDC 전용 CloudFront, S3 OAC, IAM OIDC Provider와 서비스 Role은 유지합니다. 발급자 주소는 **oidc 스택의 oidc.value.issuer**를 사용해 주세요. 쇼핑몰 도메인은 인증에 사용하지 않습니다.
>
> 1. kube-apiserver의 `--service-account-issuer`와 `--service-account-jwks-uri`를 각각 `issuer`, `jwks_uri`에 맞춥니다. 기존 API 토큰 인증과 kubelet 동작도 검증합니다. 시험마다 새 서명키를 준비하고 개인키와 JWT는 게시하거나 로그에 남기지 않습니다.
> 2. 현재 Control Plane에서 공개 JWKS와 Discovery를 추출합니다. 게시 전에 현재 서명키의 kid, issuer, jwks_uri, RS256을 비교합니다. 승인된 관리용 주체만 `bucket`의 `jwks_key`와 `discovery_key`에 차례로 게시합니다. 업무 Pod에 게시 권한을 주지 않습니다.
> 3. 전용 CloudFront에서 두 URL을 다시 읽고 현재 클러스터의 공개키와 일치하는지 확인한 뒤 #430에 알립니다. 최초에만 #430이 Provider와 Role을 생성합니다. 재시험에도 키 게시·검증은 반복합니다.
> 4. `identity` 출력 `service_accounts.value`에 맞춰 namespace, ServiceAccount와 Pod별 projected token을 구성합니다. STS audience는 `sts.amazonaws.com`, 파일은 `/var/run/secrets/aws/token`입니다. 장기 AWS 키와 RustFS 설정은 Cloud에서 제외합니다.
> 5. 해당 Pod에서 STS 호출자의 Role과 S3 허용·거부 경로를 확인합니다. 종료할 때는 PVC 정리 등 AWS 작업을 마친 뒤 이전 클러스터의 키를 신뢰 목록에서 제외하고 결과를 확인합니다. OIDC 배포, OAC, Provider, Role은 삭제하지 않습니다.

## 최초 연동 순서

아래 명령은 실제 배포가 승인된 때에만 실행한다. 관리 WSL의 `infra/srcs/terraform`에서 [실행 가이드](README.md)에 따라 환경변수를 준비한다. 출력과 verify-oidc 같은 독립 명령은 export한 값을 사용한다.

~~~bash
set -a
source .env
set +a
bash infra.sh setup --preview
bash infra.sh setup
bash infra.sh output --mode oidc
bash infra.sh up
~~~

Cloud `setup`은 관리형 데이터 버킷, 전용 CloudFront 및 OAC를 준비한다. 관리 PC의 [로컬 상태](README.md#로컬-상태-관리)에서 출력을 읽고 #432에는 연동에 필요한 값만 전달한다. 시험용 VPC 없이 실행할 수 있다. #432가 Kubernetes를 설치하고 현재 클러스터의 공개 문서를 게시한 뒤 다음 단계로 넘어간다.

| Terraform 출력 | #432에서 사용할 값 |
| --- | --- |
| `oidc.value.issuer` | `https://<전용 도메인>/oidc` 끝에 슬래시 없음 |
| `oidc.value.discovery_url` | `<issuer>/.well-known/openid-configuration` |
| `oidc.value.jwks_uri` | `<issuer>/keys.json` |
| `oidc.value.bucket`, `jwks_key`, `discovery_key` | S3 버킷, `oidc/keys.json`, `oidc/.well-known/openid-configuration` |
| `oidc.value.distribution_id`, `cache_seconds` | 캐시 무효화 대상과 최대 TTL 60초 |
| `provider_arn.value`, `service_accounts.value` | identity 적용 후 확인할 Provider와 [서비스별 역할 및 환경변수](identity.md) |

~~~bash
# #432 게시 완료 후 승인된 TF_VAR_identity_services와 TF_VAR_identity_scope 설정
bash infra.sh verify-oidc
bash infra.sh setup --identity
bash infra.sh output --mode identity
~~~

`setup --identity`는 최초 생성용이다. 기존 identity는 재사용한다. 서비스 선택이나 run, trial, 모델 버전이 달라지면 별도로 `bash infra.sh plan --mode identity`를 검토하고 `bash infra.sh apply --mode identity`로 정책을 갱신한다. Role 삭제나 교체는 보호된다. Provider 중복 등록은 금지한다.

## 게시와 종료 확인

- `kubectl get --raw /openid/v1/jwks`와 `kubectl get --raw /.well-known/openid-configuration`으로 현재 클러스터의 공개 문서를 확인한다. 실제 게시 전 키에 개인키 필드가 없는지 확인한다. [Kubernetes ServiceAccount 발급자](https://kubernetes.io/docs/tasks/configure-pod-container/configure-service-account/)
- 두 객체는 Content-Type `application/json`, Cache-Control `public, max-age=60`을 사용한다. 전용 HTTPS 경로 두 개만 GET·HEAD를 허용한다. 다른 경로는 404가 정상이다. [storage 정책](../../srcs/terraform/environments/storage/main.tf)은 전용 배포 ARN에만 두 객체 읽기를 허용한다. S3 공개 차단은 유지한다.
- [검사기](../../srcs/terraform/scripts/verify_oidc.py)는 OAC 연결 값, 공개 URL, Discovery와 공개 RSA 키 형식을 확인한다. 클러스터의 실제 서명키와 일치하는지, STS에서 신뢰하는지는 #432의 별도 확인이 필요하다. [AWS IAM 등록 조건](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_providers_create_oidc.html)
- 시험마다 동일한 issuer로 새 키를 게시한다. 같은 issuer와 ServiceAccount를 공유하는 두 시험 클러스터를 동시에 운용하지 않는다. 종료 전 업무를 중단하고 백업과 CSI 정리를 마친다. 게시 주체가 이전 공개키를 제거하고 필요하면 해당 CloudFront 경로를 무효화한다. 사용 중인 키가 없으면 JWKS 객체를 게시 중단하고 다음 시험에서 새 키로 복구한다. 캐시와 이미 발급된 STS 세션은 즉시 사라지지 않는다. 이전 토큰으로 새 세션 발급이 거부되는지 확인한다.
- `down`은 시험용 인프라만 정리한다. 공개키 게시·회수는 #432가 담당하며 자동화하지 않았다. 실행 기록에 과거 storage나 identity 소유권이 남은 경우 자동으로 인수하거나 삭제하지 않는다. 기존 서비스 배포에 묶인 issuer나 수동 등록한 Provider가 있다면 먼저 State와 신뢰 정책을 검토한다.
