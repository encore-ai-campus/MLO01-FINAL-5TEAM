# #432 VM 구축 자동화 점검과 수정 범위

기준은 `infra;#432`의 `d66a16f`와 점검 당시 별도 #430 작업본이다. [운영 VM 12대](../vm/README.md)와 [통합 플레이북](../../srcs/ansible/playbooks/onprem.yml)을 대조했다. 이전 단일 개발 VM의 VMware Tools, 공유 폴더, 스냅샷과 [개발 환경 표준화](environment/README.md)는 운영 EC2의 설치 목록에서 제외했다.

**현재 통합 실행은 Kubernetes 노드 검증에서 끝난다.** 이 문서에서 ‘별도 실행’은 운영자가 실행할 플레이북이나 스크립트가 있다는 뜻이다. ‘수동 준비’는 문서상 사용자가 제공하거나 실행하는 단계다. 과거에 누가 어떤 명령으로 설치했는지는 실행 기록이 없는 경우 확정하지 않았다.

## 1. 통합 실행과 별도 실행

| 구분 | 실제 동작 | 범위와 근거 |
|---|---|---|
| 수동 준비 | VMware VM 생성, 자원 배정, Ubuntu 24.04 설치, 계정·호스트명·IP, OpenSSH·sudo, 공개키 등록 및 지문 확인 | [VM 준비](../vm/README.md). AWS는 #430 생성 인벤토리와 접속 경로를 인수한다. 관리 장비의 키와 SSH 신뢰 설정은 별도다. |
| 수동 입력 | 인벤토리, SSH 키, sudo 및 Redis·DB 관리자·복제 인증 정보 | [배포 절차](onprem.md). 통합 플레이북이 입력을 받아 전달한다. 앱 Secret이나 앱 DB를 발급하지 않는다. |
| 통합 | SSH, hostname, CPU, RAM, sudo 검사 | [preflight](../../srcs/ansible/playbooks/preflight.yml). 루트 디스크는 출력만 한다. 메모리 기본 허용 범위는 기대값의 95~100%다. |
| 통합 | etcd 3대, PostgreSQL·Patroni, HAProxy 설치·순차 적용·검증 | [DB 실행 순서](../../srcs/ansible/playbooks/postgresql/postgresql.yml). 쓰기 5000, 읽기 5001. [전환 시험](../verification/haproxy-failover.md)은 별도 실행 기록이다. |
| 통합 | Kafka KRaft 3대 설치, 브로커 상태 검사와 변경 시 순차 재시작 | [Kafka](../../srcs/ansible/playbooks/kafka.yml). 업무 토픽 생성과 실제 발행·소비 시험은 포함하지 않는다. |
| 통합 | 단일 Redis 설치, 인증 강제, 쓰기·읽기와 AOF 확인 | [Redis 역할](../../srcs/ansible/roles/redis/tasks/main.yml). VM 전용 1대에서 AWS postgresql-01로 배치가 바뀐다. 복제·Sentinel은 범위 밖이다. |
| 통합 | 기존 가입 상태 확인, swap 해제, 네트워크 커널 설정, containerd·Kubernetes 설치, 컨트롤 플레인 Docker, kubeadm 초기화, Calico, 워커 가입 | [Kubernetes](../../srcs/ansible/playbooks/kubernetes.yml). [검증](../../srcs/ansible/roles/kubernetes/tasks/verify.yml)은 Calico·CoreDNS 및 노드 Ready·IP·역할·런타임까지다. |
| 별도 실행 | pgBackRest 설정·초기 전체 백업·예약 활성화 | [backup.yml](../../srcs/ansible/playbooks/postgresql/backup.yml)이 백업 옵션을 켠다. 저장소와 인증이 필요하며 통합 기본값은 꺼져 있다. |
| 별도 실행 | 임시 Kafka 토픽 발행·소비 시험 및 삭제 | [verify-kafka.yml](../../srcs/ansible/playbooks/verify-kafka.yml). 업무 토픽 검증과 구분한다. |
| 별도 실행 | 재생용 actions·refined 토픽 생성과 파티션·복제 상태 검증 | [kafka-replay-topics.yml](../../srcs/ansible/playbooks/kafka-replay-topics.yml)은 [실행 설정](../../srcs/kubernetes/onprem/redis-consumer-run.yaml)의 두 토픽만 처리한다. 앱 전체 토픽이 준비됐다고 볼 수 없다. |

## 2. 클러스터 구축 후 문서상 별도 작업

| 영역 | 수동 준비·실행 | 이미 코드가 담당하는 부분 |
|---|---|---|
| 앱 공통 | 네임스페이스 선정, 이미지 게시, 레지스트리 인증, 앱별 DB·계정·연결값과 Secret 준비 | [쇼핑몰 절차](../kubernetes/serving.md). DB 클러스터 설치와 앱 DB·권한 준비는 별개다. Secret 값은 저장소에 넣지 않는다. |
| 웹·추천 | 모델 PV·파일과 conversion-models PVC 준비, backend·frontend·cart-worker 적용, 릴리스별 Django migrate 1회, 실제 요청 확인 | [frontend](../../srcs/kubernetes/frontend/deployment.yaml)의 초기 컨테이너는 정적 파일을 복사한다. DB 마이그레이션을 대신하지 않는다. [backend](../../srcs/kubernetes/backend/kustomization.yaml)와 [frontend](../../srcs/kubernetes/frontend/kustomization.yaml)는 Kustomize 구성이다. 현장 시연용 터널은 AWS 기본 경로에서 제외한다. |
| 공유 스토리지 | 모델 PV, Delta 공유 경로, Airflow RWX 볼륨과 권한 준비 | [모델 PVC](../../srcs/kubernetes/onprem/conversion-models-pvc.yaml)는 기존 PV를 지정한다. [Delta PV·PVC](../../srcs/kubernetes/onprem/delta-state-nfs.yaml)는 기존 NFS 서버를 참조하며 NFS 서버를 설치하지 않는다. |
| 이벤트 처리 | Kafka 토픽·실행 ID·저장소 접근 준비 후 Spark 판정, Delta, Redis Consumer 적용 | [파이프라인 절차](../kubernetes/data-pipeline.md). [Redis Consumer](../../srcs/kubernetes/redis-consumer/kustomization.yaml)는 복구 감시와 작업 템플릿을 포함한다. 재생·일 마감·복구 실행은 초기 설치와 분리한다. |
| 학습·추적 | Airflow·MLflow DB, 인증, 이미지, 공유 PVC, 모델·데이터 경로 및 객체 저장소 준비 후 배포 | [Airflow](../airflow/README.md)의 [초기 컨테이너](../../srcs/kubernetes/airflow/components.yaml)가 메타데이터 DB 마이그레이션을 한다. [MLflow](../mlflow/README.md)는 외부 DB와 객체 저장소가 필요하다. 학습 실행은 별도다. |
| 모니터링 | Metrics Server, process-exporter, Prometheus, Grafana, 필요 시 Discord 알림 적용. 관리자 Secret, 볼륨, 수집 대상과 HPA 확인 | [모니터링 절차](../kubernetes/monitoring.md). 배포 후 지표 수집과 알림은 구성된 워크로드가 처리한다. |
| CI/CD·지원 서비스 | [Jenkins 및 Argo CD 초기 설치·앱 등록](../../srcs/kubernetes/ci-cd/README.md), [RustFS](../support/rustfs/README.md), [Nextcloud](../support/nextcloud/README.md)는 별도 절차 | 기존 CD와 팀 공용 서비스를 일괄 재설치하지 않는다. [재시작 시험](../verification/storage-restart-recovery.md)은 동작 증거이며 최초 설치 방법의 증거는 아니다. |

## 3. #432에서 수정할 폴더와 순서

경로는 infra/ 기준이다. 아래는 다음 구현 단계의 계획이다.

1. **srcs/ansible/playbooks/** — 기존 onprem 실행을 유지하고 #430 생성 인벤토리의 그룹·필수 입력을 검사한다. 공통 설치 순서와 DB 자격 증명 전달을 정리한다. 재생 토픽 입력을 환경별로 선택하고 실제 필요한 토픽 목록과 대조한다.
2. **srcs/ansible/roles/** — 기존 8개 역할은 우선 재사용한다. 앱 초기 배포와 검증 작업을 분리한다. 노드 준비 후 Secret·DB·PVC·이미지를 점검하고, 선택한 매니페스트 적용 및 rollout, 파드에서의 연결 확인을 순서대로 수행한다. 데이터 작업을 자동 시작하지 않는다.
3. **srcs/kubernetes/** — #430에서 렌더링한 결과와 기존 리소스를 대조해 누락된 환경 설정만 수정한다. 우선 확인 대상은 onprem/, spark/, delta/, redis-consumer/, airflow/, mlflow/, prometheus/다. 공통 매니페스트에 AWS 주소를 덮어쓰지 않는다.
4. **docs/ansible/** — 인수 조건, 실행 순서, 재실행 및 검증 방법을 기록한다. 명령이 달라진 경우 docs/kubernetes/, docs/airflow/, docs/mlflow/와 docs/infra-routing/의 대응 문서를 갱신한다.

### #430 인수 시 확인할 차이

- [#430](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/issues/430)의 Terraform과 생성 인벤토리는 다른 채널이 관리한다. 서비스 서버 11대를 대상으로 하고 배스천은 SSH 경유에 사용한다. VM 12대 구성과 별도로 검사한다.
- 점검 당시 #430의 render는 S3 미연결 시 프론트·호스트 설정과 Prometheus 스토리지만 생성한다. 스토리지 YAML만으로 Prometheus가 설치되지는 않는다. 해당 볼륨 사용 시 EBS CSI와 IAM 권한, 클라우드 수집 대상을 확인한다.
- #432의 [Spark 판정](../../srcs/kubernetes/spark/decision.yaml)은 Deployment다. #430의 Spark Operator용 출력과 중복 기동하지 않는다. #430의 Airflow DAG 구성도 다르다. #432에는 kubernetes-node-monitor.yml이 없으므로 이 파일은 현재 수정 대상이 아니다.
- 일부 문서는 디렉터리에 apply -f를 안내하지만 [Airflow 구성](../../srcs/kubernetes/airflow/kustomization.yaml)은 replacements를, Redis Consumer는 configMapGenerator를 사용한다. 원본은 Kustomize로 조립하고 이미 렌더링한 YAML은 개별 적용하는 경로를 구분한다.

## 4. 검증 범위

운영 인벤토리로 플레이북 12개의 구문 검사를 통과했다. 최상위 Kustomize 구성 6개(airflow, backend, frontend, redis-consumer, grafana, discord-notifier)는 로컬 렌더링에 성공했다. VM·EC2 접속이나 설치, 실제 Secret·볼륨·DB 상태, 서비스 연결과 재실행은 검증하지 않았다.
