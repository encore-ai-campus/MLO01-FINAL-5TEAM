# AWS·홈서버 Kubernetes 비용 계산과 자원 배치

[실측 기반 검토에 사용한 예산표](https://docs.google.com/spreadsheets/d/1qHicv-M3oH7cJn0Tev_z8NAXzktu6CqA21uHO8P8sVY/edit?gid=1691077440#gid=1691077440) · [#84 초기 예산표](https://docs.google.com/spreadsheets/d/1Fq3ehbfiuN_C6vOyaasdc9fB8arHJTSBjkykjE_t_Lc/edit?gid=1938380801#gid=1938380801)

## 현재 구성과 견적의 적용 범위

#185 On-Premises 인벤토리의 VM은 총 12대다. Kubernetes 워커 4대에 할당한 합계는 **28 vCPU·74 GiB**이며, PostgreSQL 3대·Kafka 3대·Redis 1대는 워커 밖에서 실행한다. [인벤토리](../../../srcs/ansible/inventories/onprem/hosts.yml)

| 현재 배포 파일의 값 | 견적 또는 시험에서의 해석 |
|---|---|
| 프론트·FastAPI 각각 CPU 목표 60%, 2~3개 | 현재 배포 파일과 과거 운영 견적 모두 최소 2개를 기준으로 한다. [프론트 HPA](../../../srcs/kubernetes/frontend/hpa.yaml) · [FastAPI HPA](../../../srcs/kubernetes/backend/hpa.yaml) |
| Spark 행동 판정·Delta 적재 각각 드라이버 1.5 vCPU·3 GiB, 실행기 2개에 각각 2 vCPU·4 GiB | 두 앱을 동시에 실행하면 요청량은 **11 vCPU·22 GiB**다. 별도 Redis 컨슈머의 CPU·메모리 요청량은 매니페스트에 지정되지 않았다. [공통 Spark 설정](../../../srcs/kubernetes/spark/resources.yaml) · [Redis 컨슈머](../../../srcs/kubernetes/redis-consumer/deployment.yaml) |
| Prometheus PVC 5 GiB, Grafana PVC 1 GiB | 두 매니페스트는 StorageClass를 지정하지 않는다. AWS에서 EBS를 사용할 경우 볼륨 유형·용량과 보유 기간으로 계산한다. [Prometheus](../../../srcs/kubernetes/prometheus/components.yaml) · [Grafana](../../../srcs/kubernetes/grafana/components.yaml) |

현재 하이브리드 설계의 AWS 대상은 재학습 구간에 사용하는 학습 EC2 한 대와 배스천 한 대다. 내부 RustFS에서 학습 입력을 읽고 학습 결과를 게시하며 내부 MLflow에 등록한다. 두 인스턴스의 가동 시간과 각 30 GiB 루트 gp3의 12월 보유 기간, 가동 중 배스천 공인 IPv4, 내부망 연결 비용을 구분한다. 전체 AWS 최신 구성도는 EC2 12대를 표시하고 원본 설명과 아래 복원 견적은 9대를 사용한다. 아래 총액과 예산 잔액은 **12월 3일 시트의 배치 조건**에 한해 적용한다. [환경별 아키텍처 안내](../../../README.md#인프라-아키텍처)

## 실측 기반 견적 검토

구글 시트의 2026년 12월 3일 오전 11시 13분 버전 기준이다. 예산은 $300, 참고 환율은 1,340원/USD다. 아래 금액은 부가세 10%를 포함한다.

| 배치 · 일정 | 낮은 사용량 | 높은 사용량 | 높은 사용량 기준 예산 잔액 |
|---|---:|---:|---:|
| 하이브리드 · 70시간 | $32.67 | $72.94 | $227.06 |
| 하이브리드 · 105시간 | $48.16 | $96.75 | $203.25 |
| 전체 AWS 온디맨드 · 70시간 | $156.11 | $185.11 | $114.89 |
| 전체 AWS 온디맨드 · 105시간 | $233.37 | **$268.88** | **$31.12** |

전체 AWS의 105시간 상단은 **360,299원**, 402,000원 예산에서 남는 금액은 **41,701원**이다. 이 견적은 EBS·EFS 요금을 제외했다. 데이터 서버 3대의 gp3 디스크는 사양에만 기록했다. [전체 예산](https://docs.google.com/spreadsheets/d/1qHicv-M3oH7cJn0Tev_z8NAXzktu6CqA21uHO8P8sVY/edit#gid=1691077440&range=A7:G18) · [전체 AWS 비용 산식](https://docs.google.com/spreadsheets/d/1qHicv-M3oH7cJn0Tev_z8NAXzktu6CqA21uHO8P8sVY/edit#gid=831384156&range=A9:F27)

| 배치 | 이 버전의 산정 기준 |
|---|---|
| 하이브리드 | Cloudflare를 통해 AWS의 웹 서버에 접속한다. 컨트롤 플레인 `t3.medium` 1대와 웹 워커 `t3.large` 2대를 운영하고, 추론과 Spark는 로컬에서 실행한다. 재학습 때 로컬 Airflow가 AWS 학습 EC2·MLflow·배스천을 기동한다. 서울 S3의 Delta·체크포인트·학습 입력·모델·대체 목록과 웹·VPN·S3 송신을 계산한다. |
| 전체 AWS | EC2 9대와 워커용 NAT를 한 가용영역에 두고, 인터넷 ALB는 두 가용영역에 연결한다. EC2, ALB, NAT, 공인 IPv4, S3, 인터넷 송신을 계산한다. |

[하이브리드 비용 산식](https://docs.google.com/spreadsheets/d/1qHicv-M3oH7cJn0Tev_z8NAXzktu6CqA21uHO8P8sVY/edit#gid=831384156&range=A64:F80) · [서버 사양과 산정 가정](https://docs.google.com/spreadsheets/d/1qHicv-M3oH7cJn0Tev_z8NAXzktu6CqA21uHO8P8sVY/edit#gid=2070858522&range=A5:G56)

## #137 후속 배치의 실측 자료

아래 측정값과 워커 사양은 이후에 검토한 배치의 시험 자료다. 위 금액은 오전 11시 13분 시트의 배치와 산식을 따른다.

### 실측 범위와 미확인 항목

| 항목 | 확보한 근거 | 견적에 적용할 조건 |
|---|---|---|
| VM 동시 기동 | 11월 30일~12월 1일 기존 VM 8대의 동시 합계에서 지표별 최대는 18.914코어, RAM 26.799 GiB, 루트 사용량 193.515 GiB였다. 시험 마스터의 루트는 최대 35.998 GiB였다. | #137 비교 시점의 내부망 계획은 9대였고 #185 인벤토리는 12대다. 8대 기록은 당시 VM만 측정한 값이다. 후속안에서는 루트 30 GiB를 가정했고, 컨트롤 플레인과 워커 각각의 이미지·로그를 포함한 디스크 사용량을 AWS 시험에서 확인한다. |
| 요청 경로 | 목표 부하에서 추천·구매 전환 예측 API 각각의 필요 파드 수·CPU·메모리는 아직 근거 로그가 연결되지 않았다. | 아래 파드 요청량은 시험 시작값이다. HPA CPU 목표는 60%다. 프론트 1~3개, 추천 API가 포함된 FastAPI는 NFR-11을 적용한 운영 견적에서 2~3개다. 최소 1개는 별도의 시험 조건이다. |
| 최대 배속 | 하루 119,424건 로컬 10배속, Redis 반영 Spark 트리거 1초에서 Kafka→Redis 지연은 p95 5.655초, p99 6.363초였다. 당시 목표는 3초·5초였다. | 10배속은 해당 로컬 시험의 재생 속도다. 팀 환경에서 지연·처리량 목표를 함께 만족하는 최대 배속과 그때의 송수신 바이트를 확인한다. |
| 일 배치 | 전체 하루 6,395,377행 품질 검사에서 120.110초, 최대 프로세스 트리 RSS 4.29 GiB였다. 로컬 Spark `local[2]`, 힙 3 GiB, 컨테이너 한도 5 GiB에서 실행한 기록이다. | 품질 검사에는 시험 요청량 2 vCPU·5 GiB를 잡는다. 인기 목록 생성은 기존 2 vCPU·4 GiB 제안으로 순차 실행한다. 두 작업과 재처리·게시를 모두 포함한 AWS 소요 시간과 최대 사용량은 미확인이다. |
| 모델 학습 | 팀 VM 관측 요약에서 추천 학습의 평균 CPU·최대 RSS는 1.05코어·4.55 GiB, 구매 전환은 1.05코어·5.13 GiB였다. | 학습 파드를 분리하는 경우 추천 1.5 vCPU·6 GiB, 구매 전환 1.5 vCPU·7 GiB를 차례로 잡는다. DAG의 동시 태스크 수는 1이지만 테스트 구성은 태스크 안에서 학습 함수를 호출하므로, 별도 학습 파드 기동과 자원 귀속은 배포 시 확인한다. |
| Airflow·MLflow | 팀 VM 컨테이너의 3초 CPU 평균은 각각 0.045·0.092코어, 기록된 최대 메모리는 약 990 MiB·1.95 GiB였다. | Airflow 0.15 vCPU·1.2 GiB와 MLflow 0.15 vCPU·2.1 GiB는 서버 몫이다. 하이브리드는 내부에서, 전체 AWS는 공용 워커에서 실행한다. |
| Redis | 2% 표본을 활동 사용자 184만 명으로 환산했다. 두 정의가 공존할 때 압축 형식은 `used_memory` 증가분 6.45 GB·RSS 7.85 GB였다. 관심 키 기본 형식(legacy)의 별도 로컬 재현값은 21.01 GB·22.90 GB다. | 두 추정 모두 운영 동시 피크, 복제·영속화 버퍼는 미포함이다. 기존 6.2 GB는 실측 전 추정이었다. AWS A·B에 주·복제본을 나눠 각각 같은 데이터와 버퍼 여유를 확보하고 A·B·C에 Sentinel을 1개씩 둔다. 노트북 VM과 AWS 서버의 Kafka·PostgreSQL 동시 사용량은 배포 형식을 정한 뒤 검증한다. |

[추천 API 최소 복제 수](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0836ad26363027bb2786f13870140a5bad540ec8/docs/요구사항_정의서.md#L236) · [재생 시험 기록](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/59f0b9d47d82de7639c4bd9a2e6fe7b470305611/data-pipeline/WEEK3_HANDOFF.md#L24) · [하루치 품질 검사 측정 조건](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/59f0b9d47d82de7639c4bd9a2e6fe7b470305611/data-pipeline/docs/week3-03-pm-20261203/README.md) · [Redis 압축 모드 키별 측정·환산](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/59f0b9d47d82de7639c4bd9a2e6fe7b470305611/data-pipeline/docs/week3-04-final-budget-20261203/README.md) · [Airflow 순차 실행 설정](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/59f0b9d47d82de7639c4bd9a2e6fe7b470305611/mlops/retraining_dag.py) · [학습 태스크 구현](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/59f0b9d47d82de7639c4bd9a2e6fe7b470305611/ml/retraining/airflow_tasks.py)

### 전체 AWS 워커 요청량

컨트롤 플레인 원안은 `c6a.xlarge`였다. 서울 리전 제공 목록과 단가표에 맞춰 후속 배치안에서는 두 환경 모두 `c5a.xlarge` 1대(4 vCPU·8 GiB, $0.172/시간)를 두는 안을 검토했다. 하이브리드와 전체 AWS 모두 인터넷용 ALB 1개에 서로 다른 두 가용영역의 퍼블릭 서브넷을 연결한다. 모든 EC2(워커·데이터·배스천 포함), NAT 게이트웨이와 EBS는 서울 A(`ap-northeast-2a`)에만 배치한다. 두 번째 가용영역의 EC2는 0대이며, 견적에는 ALB 공인 IPv4를 서브넷당 1개로 잡는다. [ALB 서브넷 요건](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/application-load-balancers.html#availability-zone-subnets) · [ALB 교차 영역 과금](https://aws.amazon.com/elasticloadbalancing/faqs/) · [서울 ALB 단가](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSELB/current/ap-northeast-2/index.json) [서울 리전 제공 인스턴스](https://docs.aws.amazon.com/ko_kr/ec2/latest/instancetypes/ec2-instance-regions.html#ec2-instance-regions-ap-northeast-2) · [서울 Linux 온디맨드 가격표](https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/ec2-ondemand-without-sec-sel/Asia%20Pacific%20%28Seoul%29/Linux/index.json)

하이브리드는 `m5a.xlarge` 워커 2대(합계 8 vCPU·32 GiB), 전체 AWS는 같은 워커 4대(합계 16 vCPU·64 GiB)를 잡는다. 하이브리드에서 웹과 추론이 각각 3개로 확장되면 해당 파드 요청만 **5.1 vCPU·6.49 GiB**다. 아래의 전체 AWS 표는 각 워커에 배치될 파드의 **요청량**을 계산한다.

| 파드·작업 | 파드당 vCPU / 메모리 | 계산할 복제 수·시점 |
|---|---|---|
| Nginx + Django | 0.30 / 576 MiB | 1~3개. Nginx 50m·64 MiB, Django 250m·512 MiB |
| FastAPI | 1.40 / 1.6 GiB | 추천·구매 전환을 한 파드에서 제공. 기존 사이드카 몫을 포함한 총예산으로 2~3개 |
| 장바구니 워커 | 0.25 / 100 MiB | 1개 가정 |
| Spark | 드라이버 1 / 3 GiB, 실행기 1 / 4 GiB | 앱당 드라이버 1개·실행기 2개. #137 기준 판정·Redis 반영 각 1세트, 합계 **6 vCPU·22 GiB** |
| Prometheus·Grafana | 각각 0.25 / 512 MiB, 0.25 / 1.5 GiB | 각 1개. 후속 배치의 Prometheus 영속 볼륨 제안은 EBS 5 GiB |
| Metrics Server·Process Exporter | 각각 0.10 / 200 MiB, 0.10 / 64 MiB | Metrics Server 1개, Process Exporter 워커당 1개(총 4개) |
| Airflow·MLflow | 각각 0.15 / 1.2 GiB, 0.15 / 2.1 GiB | 서버 각 1개. 학습 파드 별도 |
| Argo CD·Argo Rollouts | 구성 전체 1 / 2 GiB, 컨트롤러 0.10 / 0.25 GiB | 소규모 시험 가정. CI는 클러스터 외부 러너를 쓰는 경우 |
| 재생기·일 배치·학습 | 재생기 1 / 256 MiB, 품질 검사 2 / 5 GiB, 학습 최대 1.5 / 7 GiB | 해당 작업이 실행되는 구간에만 가산 |

HPA 최대(웹·FastAPI 각 3개)에서 Spark·재생·마감·학습을 제외한 합계는 **7.75 vCPU·14.58 GiB**다. #137의 실시간 Spark 2세트를 더하면 **13.75 vCPU·36.58 GiB**, 재생기까지 동시에 띄우면 **14.75 vCPU·36.83 GiB**다. 판정·Redis 반영·Delta 적재가 한 앱을 공유하는 시험안은 Spark 1세트를 쓰므로 같은 HPA 최대에서 재생기 투입 전 **10.75 vCPU·25.58 GiB**다. #137 방식에서 Delta 적재를 독립 앱으로 실행하면 그 드라이버·실행기 자원도 별도로 필요하다.

후속 워커 시험에서는 재생을 멈추고 마지막 이벤트가 처리·저장된 뒤 일 마감을 진행한다. 실시간 Spark 두 세트를 계속 두고 HPA 최대와 품질 검사가 겹치면 **15.75 vCPU·41.58 GiB**로, 노드 시스템·추가 적재 앱·카나리 파드를 배정하기 전에 명목 CPU가 0.25 vCPU만 남는다. 워커별 `Allocatable`과 기존 파드 요청량을 대조해 실제로 들어가는지 확인한다. 운영 시험에서는 재생·마감·학습 시간대와 별도 적재 앱 수를 기록해야 4대 사양을 확정할 수 있다.

**판정 증빙.** 위 링크는 공유 저장소의 측정 보고서와 구현을 가리킨다. #137 완료 확인에는 오재석의 목표 부하별 API 파드 수·메모리, 팀 최대 배속 로그, 당시 9대 설계에 대응하는 동시 기동·노드별 디스크 로그, 두 학습의 원본 `/usr/bin/time -v`와 입력 규모가 더 필요하다. 기본 형식 Redis의 로컬 재현 파일(`default-budget.json`, SHA-256 `f280fc27b7f3f4a69cb5637ae95f4d946c2464664a2074d498ac38bde88513f2`)도 공유 근거에 첨부할 대상이다. [이슈 #137](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/issues/137) · [Plane 측정·예산 완료 기준](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-44/)

아래는 #84 당시의 산정 과정이다.

## 환경별 비용 계산

2026년 11월 26일 계획 기준. 환경별 당시 금액과 단가는 #84 초기 예산표에서 확인한다.

| 환경 | 비용에 포함하는 항목 | 산정 기준 |
|---|---|---|
| 홈서버 | 기존 PC·회선·공유 저장소 사용. 전기료와 신규 장비비는 별도 | 기본 구성의 추가 클라우드 지출은 0원 |
| 홈서버 + AWS | 일 마감용 EC2 1대와 공인 IPv4 가동료, EBS·S3 비용 | 하루치 10배속 재생 144분 동안 EC2 중지. 마감 1회 **20분 가정**으로 30회면 10시간. 재학습은 별도 |
| AWS 전체 | EC2 9대 가동료와 스토리지·네트워크 비용 | 총 70시간·105시간 비교. 시연 14시간은 온디맨드, 테스트는 스팟 워커 0·1·2대로 비교 |

## 11월 26일 배치와 자원

| 노드 | 공통 서비스 | 서비스 + 시스템 예약량¹ | AWS EC2 | 홈서버 VM 할당량¹ |
|---|---|---:|---|---:|
| 1 | Kubernetes 컨트롤 플레인 | 실측 전 | t3.xlarge | 4 / 8 |
| 2 | Kafka ①, Spark 익스큐터 ①, FastAPI 2개, Prometheus | 5.85 / 19.125 | t3.2xlarge | 8 / 24 |
| 3 | Nginx, Django 2개, Redis, 장바구니 워커 | 3.10 / 13.875 | t3.xlarge | 6 / 22 |
| 4 | Kafka ②, Spark 드라이버, 데이터 재생기, Jenkins 컨트롤러, Argo CD·Rollouts | 5.25 / 22.75 | t3.2xlarge | 8 / 24 |
| 5 | Kafka ③, Spark 익스큐터 ②, Airflow, MLflow, Grafana | 5.25 / 약 19.5 | t3.2xlarge | 8 / 22 |

¹ 숫자 쌍은 **vCPU / GiB** 순서다. 서비스 예약량에는 워커당 시스템 몫 1 vCPU / 2 GiB가 들어간다. 홈서버 VM 할당량은 VMware에서 해당 노드에 줄 전체 용량이다. 아래 전용 DB는 별도로 계산한다.

- **홈서버** — PC당 12코어·16논리 프로세서·32 GiB 기준. Kubernetes VM 5개와 DB VM 3개에 총 37 vCPU / 103 GiB를 배정한다. 호스트용 RAM은 PC 순서대로 22·8·9·8·10 GiB, 합계 57 GiB다.
- **AWS** — 위 노드 5대에 PostgreSQL 전용 `t3.micro` 3대와 관리용 배스천 `t3a.micro` 1대를 더해 총 9대다. 3번은 퍼블릭 웹 진입점이다.
- **웹 배치** — Django는 3번에 고정한다. 표는 평시 FastAPI 2개가 2번에 있는 경우이며, 새 백엔드 Pod는 2·4·5번 중 자리가 있는 노드에 배치한다.

### 서비스별 산정 근거

| 서비스 | 배정량 (vCPU / GiB) | 배치 근거 |
|---|---|---|
| 홈서버 PostgreSQL | VM당 1 / 1 | PC 1에 주 DB와 대기 DB, PC 3에 대기 DB를 둔다. PC 1 장애 시 PC 3에 복제본이 남는다. |
| Kafka | 브로커당 0.5 / 10 | 세 워커에 분산해 한 워커 장애의 영향을 브로커 하나로 제한한다. |
| 실시간 Spark | 드라이버 1 / 1.5, 익스큐터당 1.5 / 3 | 드라이버 1개와 익스큐터 2개로 시작한다. |
| Redis · 재생기 | Redis 1 / 10, 재생기 1 / 5 | Redis는 웹 요청을 처리하는 노드에, 재생기는 데이터 처리 워커에 배치한다. |
| Prometheus · Grafana | Prometheus 0.25 / 1, Grafana 0.75 / 1.5 | 기존 206번의 11월 8~20일 메모리(PSS) 평균·최대는 각각 218.5·365.9 MiB, 883.9·960.6 MiB였다. Grafana는 플러그인을 포함한다. |

홈서버 DB는 내부망에, AWS DB는 공인 IP 없는 프라이빗 서브넷에 두고 앱·복제·관리 경로에서만 접근하도록 계획한다.

## 11월 26일 동시 실행 조건

Jenkins가 테스트한 이미지의 digest를 배포 저장소에 기록하면 Argo CD가 변경을 적용하고 Argo Rollouts가 카나리를 진행한다. 프론트·백엔드 모두 `maxSurge: 1`, `maxUnavailable: 0`을 기준으로 추가 Pod 한 개의 자리를 확보한다.

| 상황 | 필요한 자원 (vCPU / GiB) | 운영 방법과 남는 자원 |
|---|---|---|
| 프론트 카나리 | 사이드카 포함 추가 0.30 / 0.5625 | 3번에 배치. AWS는 0.60 / 1.5625, 홈서버는 2.60 / 7.5625가 남는다. |
| 백엔드 카나리 | 사이드카 포함 추가 1.30 / 1.5625 | 5번에 배치한 경우 AWS는 1.45 / 약 10.94, 홈서버는 1.45 / 약 0.94가 남는다. |
| 홈 4번 재생 + 빌드 | 합계 7.25 / **26.75** | VM 메모리 **24 GiB**를 초과한다. 재생기를 내린 뒤 빌드하거나 빌드 에이전트를 3번에 둔다. 후자의 경우 프론트 카나리까지 포함한 3번 사용량은 5.40 / 18.4375다. |
| AWS 4번 재생 + 빌드 | 빌드 에이전트 추가 2 / 4 | 같은 노드에서 동시 실행할 수 있는 계획이다. 계산상 0.75 / 5.25가 남는다. |

## 11월 26일 검증 상태

당시 배정값은 배포 전 산술 검토 결과다. 다음 항목을 검증 대상으로 기록했다.

- **배포·복구** — 노드의 할당 가능 자원과 Pod 요청량 대조, 카나리 전환·롤백, PC 1 장애 후 DB 자동 승격과 쓰기 재개.
- **처리 성능** — 같은 입력을 초당 15건과 150건으로 재생해 Kafka 적체, Spark 처리율·배치 시간, 익스큐터 CPU·메모리, 재생 후 적체 해소 시간을 측정한다. 적체가 지속되면 원인을 확인하고 증설 여부를 결정한다.
- **동시 부하** — 일 배치와 실시간 처리의 동시 실행, 새 수집 대상과 대시보드 부하에서의 모니터링 Pod 메모리를 확인한다.

<details>
<summary>이전 산정 기록 펼치기 · 2026-11-26 변경 전</summary>

### 이전 AWS Spark 자원 배치 계획

EC2는 Kubernetes 5대(1·3번 t3.xlarge, 2·4·5번 t3.2xlarge), PostgreSQL 3대(t3.micro), 퍼블릭 배스천 1대(t3a.micro, 2 vCPU·1 GiB)로 구성한다. 총 9대, 40 vCPU·132 GiB다.

실시간 처리 작업을 Spark 애플리케이션 하나로 묶는다. 드라이버 1개에 1.5 vCPU·3 GiB, 익스큐터 2개에 각각 2.5 vCPU·6 GiB를 배정한다. 상시 Spark 합계는 6.5 vCPU·15 GiB다. 메모리는 Pod 단위 총예산이며 Spark 힙과 오버헤드를 포함한다.

| 노드 | Spark 배치 | 기타 서비스 및 시스템 몫을 반영한 CPU 여유 | RAM 여유 |
|---|---|---:|---:|
| 1번 컨트롤 플레인 | 앱 배정 없음 | 앱 예산 0 | 앱 예산 0 |
| 2번 프라이빗 | 익스큐터 1개 | 1.15 vCPU | 6.875 GiB |
| 3번 퍼블릭 · t3.xlarge | Spark 배정 없음 | 0.40 vCPU | 1.125 GiB |
| 4번 프라이빗 · t3.2xlarge | 드라이버 1개 | 3.40 vCPU | 9.75 GiB |
| 5번 프라이빗 | 익스큐터 1개 | 1.75 vCPU | 5.5 GiB |
| 프라이빗 워커 합계 | 드라이버 1개·익스큐터 2개 | 6.30 vCPU | 22.125 GiB |

2·4·5번 프라이빗 워커에는 Kafka 브로커를 하나씩 배치한다. 브로커당 배정량은 0.5 vCPU·13 GiB이며, 세 브로커의 합계는 1.5 vCPU·39 GiB다. 표는 이 배정량과 시스템 예약을 반영한 계획값이다. 3번은 데이터 재생기와 Redis를 포함해 서비스에 2.60 vCPU·12.875 GiB, 시스템에 1 vCPU·2 GiB를 배정한다. 워커 4대의 전체 여유는 6.70 vCPU·23.25 GiB다. 드라이버를 재시작하면 같은 앱에 묶인 실시간 처리도 함께 재시작된다.

### Jenkins CI, Argo CD 동기화와 Argo Rollouts 카나리 배포

4번 워커에서 Jenkins가 커밋을 체크아웃해 테스트하고, 성공하면 컨테이너 이미지를 빌드해 레지스트리에 푸시한다. 레지스트리 종류와 주소는 미정이다. 푸시가 성공하면 Jenkins가 배포용 Git 저장소의 웹/API Rollout 매니페스트에 새 이미지 digest를 커밋한다. 4번의 Argo CD는 자동 동기화로 그 변경을 클러스터에 적용한다. Argo Rollouts 컨트롤러가 새 ReplicaSet을 만들고 카나리 단계를 진행한다. Django 프론트 Pod는 3번 퍼블릭 워커에 고정한다. FastAPI 백엔드 Pod는 2·4·5번 프라이빗 워커 중 요청량을 수용할 수 있는 노드에 스케줄링한다. 노드별 잔여량 표는 평소 FastAPI 2개가 2번에 있는 배치 예시로 계산했다. 카나리에서 새 Pod 1개를 추가하는 경우, 사이드카 포함 프론트 요청량 0.30 vCPU·0.5625 GiB는 3번에 들어가고, 백엔드 요청량 1.30 vCPU·1.5625 GiB는 현재 평시 예산에서 4번 또는 5번에 들어간다. 실제 배치 노드에 따라 배포 후 잔여량이 달라진다.

| 4번 구성 | CPU 예산 | RAM 예산 | 실행 시점 |
|---|---:|---:|---|
| Jenkins 컨트롤러 | 0.50 vCPU | 2 GiB | 상시 |
| Argo CD 전체 | 1.00 vCPU | 2 GiB | 상시, 소규모 비고가용성 구성의 초기 추정 합계 |
| Argo Rollouts 컨트롤러 | 0.10 vCPU | 0.25 GiB | 상시, 초기 추정 |
| Jenkins 빌드 에이전트 | 2 vCPU | 4 GiB | 빌드 시 1개 |

상단 노드 표는 Jenkins·Argo CD·Argo Rollouts의 상시 자원을 포함한 평시 기준이다. 빌드 중 4번의 여유는 1.40 vCPU·5.75 GiB다. 빌드 캐시와 작업 공간용 디스크는 50 GB를 초기 예산으로 잡는다. 카나리 배포 때 잠시 늘어나는 웹/API Pod와 사이드카의 자원은 해당 서비스 노드에서 별도로 확보한다.

### 일 배치

일 배치는 별도 예약 Spark 앱으로 실행한다. 일 배치 최소 추정량은 앱 전체 4 vCPU다. 실시간 앱이 실행 중이고 CI 빌드가 없을 때 프라이빗 워커 합계 여유는 6.30 vCPU·22.125 GiB, 4번 단독 여유는 3.40 vCPU·9.75 GiB다. 일 배치 하단 추정치 4 vCPU·8 GiB 전체를 4번에 두려면 CPU 0.60 vCPU를 더 확보해야 한다. 예시로 배치 드라이버(1 vCPU·2 GiB)는 5번에, 익스큐터(3 vCPU·6 GiB)는 4번에 두면 현재 예산에 들어간다. 상단 추정치 8 vCPU는 프라이빗 전체 여유를 초과한다. 실행 시간과 실제 소요 자원은 미확정이다.

### 기존 부하 시험의 증설 가정

일 배치와 CI 빌드가 실행되지 않는 동안에는 4번에 세 번째 익스큐터(2.5 vCPU·6 GiB)를 추가할 공간이 있다. 추가 시 4번 여유는 0.90 vCPU·3.75 GiB이므로 일 배치 동시 실행 예산을 다시 확인한다.

상태는 배포 전 계획이며 부하 시험 결과는 미측정이다.

</details>
