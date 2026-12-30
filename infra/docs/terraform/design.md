# #430 단일 AZ 배치와 비용

[실행 가이드](README.md) · [원본 EC2 배치도](../../../docs/images/infra_all_aws.png) · [Kubernetes 진입점](../../srcs/kubernetes/overlays/cloud/frontend/kustomization.yaml)

## 관리 단위

| 모드 | 대상 | 삭제 영향 |
|---|---|---|
| network | 서울 A의 Public·Private /24 각 하나, IGW, NAT Gateway 1개, EIP 2개(NAT·배스천), S3 Gateway Endpoint, SSH 보안 그룹 | 다른 컴퓨팅 환경을 먼저 정리한다. |
| bastion | 고정 EIP를 연결하는 t3a.micro 1대 | 배스천만 교체하면 주소는 유지된다. network 삭제 시 직접 만든 EIP만 반환한다. |
| cloud | 아래 서비스용 11대, CloudFront, 단일 AZ Internal NLB, 워커 대상 그룹, 선택형 데이터 버킷 참조 | 기본 종료 시 EBS와 별도 S3를 유지한다. |
| oidc | 전용 CloudFront, OAC 및 [공개 경로](oidc.md) | 상시 유지 |
| identity | IAM OIDC Provider와 [서비스별 IAM](identity.md) | 시험 종료 후에도 유지 |
| hybrid | 재학습 m5a.xlarge 1대, 선택형 [전원 제어 및 시간 제한](hybrid-power.md)과 TGW 경로 | 공통 네트워크를 유지한다. 선택한 경로는 공용 Private 라우팅 테이블에 적용되므로 다른 서비스가 이에 의존하지 않도록 한다. |
| storage | 앱 데이터와 [PostgreSQL 백업](pgbackrest.md) 전용 S3 버킷을 각각 관리 | 별도 상태와 삭제 보호 적용, Cloud 종료 후에도 두 버킷 유지 |

일곱 스택을 한 PC의 [로컬 상태](README.md#로컬-상태-관리)로 관리한다. Hybrid와 Cloud가 network와 선택형 bastion의 상태를 공유한다. S3 Gateway Endpoint는 공통 네트워크의 라우팅 구성이다. Hybrid는 S3 버킷을 만들지 않는다.

기존 문서의 9대 견적과 ALB 그림은 이전 안이다. #430의 역할은 배치도, 기종과 용량은 [상향 견적](https://docs.google.com/spreadsheets/d/1qHicv-M3oH7cJn0Tev_z8NAXzktu6CqA21uHO8P8sVY/edit#gid=2070858522&range=A5:G13)을 따른다. 배스천은 요청에 따라 nano에서 micro로 변경했다. 12대에 배스천을 포함한다. 배스천과 하이브리드 서버는 cloud 명령으로 생성되지 않는다.

| 역할 | 대수 | 인스턴스 | 1대당 gp3 루트 |
|---|---:|---|---:|
| control-plane | 1 | c5a.xlarge | 30 GiB |
| k8s-01~04 | 4 | m5a.xlarge | 50 GiB |
| postgresql-01 + Redis | 1 | r5a.large | 50 GiB |
| postgresql-02~03 | 2 | t3.small | 50 GiB |
| kafka-01~03 | 3 | m5a.large | 50 GiB |
| bastion | 1 | t3a.micro | 30 GiB |

[비용 산식 18행](https://docs.google.com/spreadsheets/d/1qHicv-M3oH7cJn0Tev_z8NAXzktu6CqA21uHO8P8sVY/edit#gid=831384156&range=A6:F27)의 565 GiB는 프라이빗 루트 530 + 배스천 30 + Prometheus PVC 5다. Grafana PVC 1 GiB를 추가하면 총 566 GiB다. 워커 4대의 30 → 50 GiB 증설분 80 GiB가 포함됐다. 데이터 서버도 OS 포함 각각 50 GiB이며 별도 데이터 디스크는 없다. 암호화된 루트 gp3는 기본 종료 후에도 남는다. PVC는 [클라우드용 StorageClass](../../srcs/kubernetes/overlays/cloud/prometheus-storage.yaml)를 통해 첫 소비자 배치 시 생성된다. [준비·삭제 절차](README.md)를 따른다.

PG01은 Redis 동거 호스트이며 Patroni 승격으로 주 서버가 바뀔 수 있다. PG01은 16 GiB, 복제본은 각 2 GiB에 Standard 크레딧을 사용한다. 배포 전 백업·승격 중 메모리와 CPU 크레딧을 점검한다. `TF_VAR_sizes`로 [크기 맵 전체](../../srcs/terraform/environments/cloud/inputs.tf)를 교체하면 견적도 수정한다.

## 요청과 데이터 경로

~~~text
브라우저 HTTPS → CloudFront 기본 도메인 → VPC Origin HTTP
  → Internal NLB TCP 80 → 워커 4대 NodePort 30080 (Local)
  → 독립 Envoy 파드 8080 (#432) → frontend-headless 8080
  → 프론트 파드 Nginx 8080 → Django 8000 → Envoy 사이드카 8081 → backend-headless
~~~

- CloudFront가 HTTP를 HTTPS로 전환하고 HSTS 1년을 설정한다. 하위 도메인·preload는 제외한다. 기본 캐시는 꺼 두고 /static/*는 300초 기본 TTL로 캐싱한다. [OIDC 공개 문서](oidc.md)는 독립 CloudFront의 S3 Origin에서 두 파일만 기본·최대 60초로 캐싱한다. 동적 요청은 쿠키, Host, 쿼리, CloudFront-Forwarded-Proto를 전달한다. 내부 구간은 평문이다.
- CloudFront 관리 접두사 목록만 NLB의 80번에 허용한다. NLB 보안 그룹만 워커의 30080번에 접근하도록 한다. 프론트엔드 별도 EC2, 공개 ALB, cloudflared는 사용하지 않는다. 기존 frontend와 backend Service는 유지한다.
- #430의 [frontend-nodeport](../../srcs/kubernetes/overlays/cloud/frontend/service-nodeport.yaml)는 `app: frontend-envoy`를 선택한다. #432가 같은 네임스페이스에 독립 Envoy를 분산 배치한다. Envoy는 `app: frontend`를 선택하는 frontend-headless로 전달한다.
- NLB는 Envoy를 거쳐 Nginx가 /static/storefront.css에 HTTP 200을 반환하는지 검사한다. Local 정책이므로 준비된 진입 Envoy가 없는 워커는 정상 대상이 되지 않는다. 프론트 파드는 다른 워커에 있어도 된다. 정적 파일 검사만으로 DB나 Django의 정상 동작을 보장할 수 없다. 모든 대상이 비정상이면 NLB가 비정상 대상으로도 전송할 수 있다. 단일 AZ 장애와 요청 진행 중 실패는 별도로 다룬다.
- 워커 SG에서 사설 EC2 11대의 node_exporter로 TCP 9100 송수신을 허용한다. #432가 각 노드의 사설 IP와 워커에서 실행하는 Prometheus 수집 대상을 설정한다. 배스천과 인터넷에는 열지 않는다.
- 모든 VM에 IMDSv2를 요구한다. Cloud 워커는 hop limit 1이며 S3 프로필이 없다. [서비스별 Web Identity](identity.md)는 업무 SA와 STS 토큰으로 S3에 접근한다. PostgreSQL 백업은 별도 전용 EC2 프로필을 사용한다.
- PostgreSQL 3대만 [pgBackRest 전용 프로필](pgbackrest.md)을 사용한다. 별도 백업 서버는 없다. 아래 비용표에 새 백업 버킷의 저장·요청 비용은 포함하지 않았다.
- Terraform 상태는 관리 PC의 `states/`에 저장한다. S3는 Cloud 데이터와 OIDC 공개 문서용이다. 새 데이터 버킷은 공개 차단, 암호화, TLS 강제, 버전 관리를 사용한다. 기존 버킷은 정책·버전 관리·암호화를 별도로 확인한다. 외부 KMS 키 권한은 포함하지 않는다.

## 예산 민감도

서울 Linux 온디맨드, 배스천 포함, 부가세 10%, 예산 환율 1,340원/USD 기준이다. 금액은 세후 센트로 반올림한 뒤 원화로 환산한다. 일정별 예산은 각각 402,000원이다.

| 가정 | 70시간 (낮음~높음) | 105시간 (낮음~높음) |
|---|---:|---:|
| **견적 기준 · EBS까지 시험 직후 별도 삭제** | $133.81~161.31 | $199.92~233.18 |
| 기본에서 배스천과 그 루트 제외 | $132.62~160.12 | $198.13~231.39 |
| 비교 · EBS만 한 달 유지 | $185.06~212.55 | $248.45~281.70 |
| 비교 · EC2만 중지하고 EBS·NAT·EIP·NLB 730시간 유지 | $251.49~278.98 | $311.35~344.61 |

**기본 견적 상단은 70시간 216,155원, 105시간 312,461원이다.** 시험마다 생성부터 정리 완료까지의 시간을 합산한다. EBS는 월 요금 × 시험 시간 / 730으로 추산한다. 필요한 데이터를 먼저 내보낸 뒤 [종료 절차](README.md#5-종료와-비용-정리)에 따라 PVC와 시험 환경을 정리한다. EC2 중지만으로는 EBS와 네트워크 과금이 계속된다. 시험 종료 후에도 Cloud 데이터 S3와 OIDC 전용 배포를 유지한다. 잔여 저장료와 배포 사용료는 별도다.

- 세전 EC2 시간당 0.172 + 4×0.212 + 0.136 + 2×0.026 + 3×0.106 + 0.0117 = $1.5377. gp3 월 565×0.0912 = $51.528.
- NAT 시간당 $0.059 및 GB당 $0.059, 공인 IPv4는 NAT와 배스천 각 시간당 $0.005. 배스천 유무와 관계없이 두 주소 모두 network 유지 시간으로 계산한다. Internal NLB는 시간당 $0.0225와 NLCU당 $0.006. 평균 0.25~1 NLCU는 시나리오 가정이며 유휴 시 사용량은 0으로 잡았다.
- 기존 표의 NAT 2~10 / 3~15 GB와 S3 저장·쓰기·읽기 합계 $2.4405~26.6491 / $2.9315~31.9861을 각각 적용했다. NAT는 기존 워커 전용에서 프라이빗 전체로 확대됐다. 추가 100 GB 처리 시 세후 $6.49가 더 든다. 같은 리전 S3는 Gateway Endpoint를 쓴다.
- 기존 ALB와 해당 공인 주소 2개, 기존 직접 인터넷 송신 항목은 제외했다. CloudFront 종량제 계정에 월 1 TB·요청 1천만 건 무료 한도가 충분히 남아 있고 추가 유료 송신이 없다고 가정했다. 무료량 초과, 업로드의 오리진 전송, 기타 인터넷 송신, 스냅샷, 별도 PVC, S3 추가 버전, 하이브리드, 시간 올림은 별도다.
- [계산기](../../srcs/terraform/scripts/budget.py)는 Terraform 디렉터리에서 `python scripts/budget.py`로 실행한다. `--network-month`, `--ebs-month`, `--no-bastion`으로 조건을 바꾸고 `--extra-nat-gb 100 --extra-usd 5`로 추가 처리량과 기타 세전 비용을 넣는다.

[CloudFront 무료량](https://aws.amazon.com/cloudfront/faqs/) · [서울 EC2·NAT·EBS 단가 CSV](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/ap-northeast-2/index.csv) · [서울 NLB 단가](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSELB/current/ap-northeast-2/index.json) · [공인 IPv4 단가](https://aws.amazon.com/vpc/pricing/) · [CloudFront VPC Origins](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html)

## 이관 근거

database1의 network, compute, security-groups, security-rules, data-lake 버킷 보호 설정을 선별했다. third-project 커밋 682b5db0의 독립 배스천에서 EC2 설정을 가져오고 기존 키 페어를 재사용하게 했다. 기존 계정·키·State·EIP·프록시·ALB·다중 계정 피어링은 이관하지 않았다.
