# 쇼핑·추천 서비스 인프라

## 인프라 아키텍처

On-Premises는 물리 PC 5대의 VM 12대로 구성합니다. Kubernetes 5대에서 웹·추론과 데이터 작업을 실행하고 PostgreSQL 3대, Kafka 3대, Redis 1대는 전용 VM에 둡니다. [VM별 주소와 사양](srcs/ansible/inventories/onprem/hosts.yml)

하이브리드는 기존 Cloudflare Tunnel과 내부 서비스를 유지하며 재학습에 AWS EC2를 사용합니다. [#430 Terraform](docs/terraform/README.md)의 전체 AWS 환경은 서울 단일 AZ에서 CloudFront → Internal NLB → 워커 NodePort로 연결합니다. 서비스 11대와 별도 배스천 1대가 [기존 배치도](../docs/images/infra_all_aws.png)의 12대입니다. 기존 그림의 공개 ALB는 이 구성에서 사용하지 않습니다.

하이브리드 학습 시 [학습 EC2 준비, VM의 SSH 터널과 Airflow 실행 위치 설정](docs/ansible/hybrid.md)을 따릅니다. 기본 실행 위치는 VM입니다.

## 배포와 운영

[서비스 배포 검증과 실패 복구](docs/kubernetes/release.md)

1. **서버 준비** — VM 생성 후 Ansible로 데이터 서비스와 Kubernetes를 구성하고 노드 5대의 Ready 상태를 확인합니다. [VM 준비](docs/vm/README.md) · [On-Premises 배포](docs/ansible/onprem.md)
2. **쇼핑몰 배포** — 이미지 인증과 앱 Secret을 준비하고 백엔드·프론트·장바구니 워커를 배포한 뒤 외부 접속을 연결합니다. [쇼핑몰과 터널](docs/kubernetes/serving.md)
3. **모니터링** — HPA에 CPU 값이 표시되는지 확인하고 부하 시험 전에 워커 지표 수집을 시작합니다. [Metrics Server·Prometheus·Grafana](docs/kubernetes/monitoring.md)
4. **데이터 처리와 학습** — Kafka 이벤트를 판정해 Redis에 반영하고 Delta에 적재합니다. 재생과 일 마감을 확인한 뒤 학습 절차를 따릅니다. [데이터 파이프라인](docs/kubernetes/data-pipeline.md) · [Airflow](docs/airflow/README.md) · [MLflow](docs/mlflow/README.md)

## 장애 검증

워커 1대 장애 시 추천 응답 목표는 7초, 프론트·백엔드 복제본 복구 목표는 120초입니다. 두 목표 모두 새 설정으로 재검증해야 합니다.

[설계 근거](docs/architecture/345-web-failover.md) · [노드 설정](docs/ansible/onprem.md) · [웹 배포와 복원](docs/kubernetes/serving.md) · [워커 장애 시험 기록](docs/verification/worker-failover.md)

## 배치 근거와 비용

기존 전체 AWS 견적은 EC2 9대를 기준으로 계산했습니다. [12대 기준 시험 비용과 제외 항목](docs/terraform/design.md#예산-민감도)을 별도로 정리했습니다. [배치와 자원 산정 근거](docs/architecture/홈서버_11월_아키텍처와_설계근거.md) · [비용 계산서와 당시 가정](docs/architecture/cost/AWS·홈서버_Kubernetes_비용_계산.md)

## 폴더 구조

[Ansible 플레이북](srcs/ansible/) · [Kubernetes 배포 파일](srcs/kubernetes/) · [지원 서비스](srcs/support/) · [소스 파일별 안내](docs/infra-routing/README-ROUTING.md) · [VM·AWS 자동화 설계](docs/infra-layout.md)

팀 공용 서비스는 별도로 관리합니다. [RustFS 객체 저장소](docs/support/rustfs/README.md) · [Nextcloud 파일 공유](docs/support/nextcloud/README.md) · [데이터 스택 호환성 기록](docs/support/compatibility/README.md)
