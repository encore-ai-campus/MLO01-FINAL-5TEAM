# MLO01-FINAL-5TEAM 인프라

홈서버에서 시작해 하이브리드(홈서버 + AWS), AWS 클라우드로 확장합니다. 세 환경은 Ubuntu 24.04 LTS를 기준으로 하며, VM 생성·AWS 자원 생성·서비스 설치 중 필요한 작업만 선택하도록 설계합니다.

쇼핑·추천 서비스의 웹 요청은 Django와 FastAPI가 처리합니다. 사용자 행동 이벤트는 Kafka가 수집하고 Spark가 처리해 Redis에 최신 상태를 반영하고 Delta Lake에 이력을 저장합니다.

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

홈서버와 AWS의 서비스 설치·설정에는 공통 Ansible 역할과 `production` 인벤토리 하나를 사용합니다. 홈서버 단독, 하이브리드, AWS 전체 배포는 위의 배치안이며, 인벤토리에서 `homeserver`·`aws` 위치 그룹과 `postgresql`·`kafka`·`spark` 같은 서비스 그룹을 조합해 실행 범위를 정합니다.

Ansible 실행 환경에서 각 서버의 사설 주소로 SSH 접속할 수 있어야 합니다. 홈서버와 AWS를 함께 배포할 때는 VPN을 통해 양쪽 주소에 접근합니다. 접속 IP와 SSH 포트는 각각 `ansible_host`, `ansible_port`에 지정하고, 서비스의 수신 포트는 해당 역할의 설정으로 관리합니다. 위치별 접속 설정과 서비스별 공통 설정은 `group_vars/`에 둡니다.

서비스별 플레이북으로 필요한 작업을 선택합니다. 예를 들어 Kafka를 홈서버에만 배포할 때는 `kafka.yml`에 `--limit 'homeserver:&kafka'`를 지정하고, 적용 전에 `--list-hosts`로 대상 목록을 확인합니다. PostgreSQL 클러스터를 구성할 때는 `postgresql.yml`에서 PostgreSQL·Patroni·etcd·HAProxy 대상 전체를 함께 지정합니다.

PostgreSQL 배포 진입점은 [`playbooks/postgresql/postgresql.yml`](srcs/ansible/playbooks/postgresql/postgresql.yml)입니다. 배포 전에 운영 인벤토리에 서버 주소, SSH 계정, PostgreSQL·etcd·HAProxy 그룹과 클러스터별 설정을 지정합니다. `production` 인벤토리와 Kafka·Spark·모니터링 플레이북은 추가할 구성입니다.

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
    │   │   └── production/
    │   │       ├── hosts.yml  # 홈서버·AWS 호스트와 서비스 그룹
    │   │       └── group_vars/ # 위치별 접속 설정과 서비스별 변수
    │   ├── playbooks/         # 서비스별 실행 절차
    │   │   ├── postgresql/
    │   │   │   ├── postgresql.yml # PostgreSQL·Patroni·etcd·HAProxy 배포
    │   │   │   ├── postgresql-preflight.yml # 배포 전 검사
    │   │   │   └── verify-postgresql.yml    # 조회 전용 검증
    │   │   ├── kafka.yml
    │   │   ├── spark.yml
    │   │   └── monitoring.yml
    │   └── roles/             # 홈서버와 AWS에서 공유하는 설치·설정 작업
    └── support/               # 팀 지원 작업
        ├── nextcloud/         # 팀 파일 공유
        └── compatibility/     # Kafka·Spark·Delta Lake·Feast 호환성 검사
```

VM 생성과 AWS 자원 생성의 실행 범위는 [인프라 작업 선택 기준](docs/infra-layout.md)에서 확인합니다.

[환경별 배치 계획](docs/architecture/cost/) · [호환성 검증 결과](docs/support/compatibility/README.md) · [검증 실행 파일](srcs/support/compatibility/) · [인프라 경로 안내](docs/infra-routing/README-ROUTING.md)
