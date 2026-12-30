# #432 AWS 초기 배포와 GitOps 인수 범위

## 비교 기준

- [GitOps main 8110777](https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps/tree/8110777/apps)과 현지 체크아웃 7a86eb9의 추적 파일 차이는 없다. [앱 소유권](https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps/blob/8110777/migration/ownership/sources.yaml)과 앱 14개를 대조했다.
- [팀 dev fa85db6의 CI/CD](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/tree/fa85db6/infra/srcs/kubernetes/ci-cd)와 #430 작업 디렉터리의 미커밋 AWS 설정을 사용했다. 원격 main·dev HEAD를 대조했다. #432 기준은 d66a16f와 현재 미커밋 작업이다.
- kubectl kustomize로 14개 앱을 렌더링하고 #430 test_cloud.fixture와 scripts/render.py의 render를 실행했다. 기본 모의 S3 연결 시 11개 출력 묶음, 미연결 시 frontend와 prometheus-storage만 나온다. CLOUD_DAILY_IMAGE 추가 입력에 따른 airflow-task는 별도 조건이다. 모의 IP, 도메인, 버킷은 운영 입력으로 사용하지 않는다.
- 기존 Jenkinsfile 7개와 관련 스크립트를 정적 대조했다. 스킬의 부분 구문 경고가 발생한 dispatcher, rebuild, argocd, config-review는 소스 호출부를 직접 확인했다. ml-build-agent.yaml은 스킬 분석 오류가 있었고 CI/CD YAML은 별도 PyYAML 로딩에 성공했다. Jenkins 실행, 사용 중인 플래그·자격 증명, Argo CD 실동기화, AWS 접근은 확인하지 않았다.

## 핵심 결정 제안

GitOps 앱별로 AWS 배포 버전을 명시하고, #430 렌더 결과는 AWS 설정 대조와 환경값 인수에 쓴다. #432는 기반 서비스, 외부 의존성, Argo CD 및 AWS Application 등록과 검증을 담당한다. 같은 리소스를 Ansible과 Argo CD가 각각 apply하지 않는다. 기존 #432 [직접 배포](../../srcs/ansible/playbooks/cloud-frontend.yml)는 전환 전 경로다. GitOps로 전환할 때 frontend.yaml 적용을 빼고 실제 Service 조회와 독립 Envoy 적용·검증만 남긴다.

웹 이미지가 GitOps web-sha-fa85db6(966b9719…)과 #430 web-v2026122301(2aaf7603…)으로 다르다. API도 api-sha-fa85db6(84cfb9bb…)과 api-sha-94cecde(ca6dcc04…)로 다르다. #430 출력 전체를 GitOps에 덮어쓰지 않는다. AWS별 이미지 승격이 필요하면 기존 apps의 변경이 AWS에 그대로 전파되지 않도록 AWS 전용 digest 고정과 승인 절차를 둔다.

## 14개 앱 대조표

| GitOps apps 하위 | #430 모의 출력과 차이 | GitOps AWS 작업 | #432 인수·검증 |
|---|---|---|---|
| frontend | NodePort·cloud-viewer 추가, Nginx와 프록시 설정 차이. 기존 GitOps의 screen-live-clock 참조는 #430 출력에 없음 | CloudFront 호스트·프로토콜, NodePort 30080 Local → frontend-envoy:8080, frontend-headless 및 내부 Envoy 유지. 화면 시간 설정을 검토 | 독립 Envoy만 설치. frontend-envoy라는 프론트 내부 설정과 frontend-ingress-envoy 설정을 구분. Ready 워커와 CSS 200 확인 |
| backend | backend-runtime의 버킷·리전·S3 접근 변경 | 온프레미스 주소 제거, AWS 런타임 설정과 승인 이미지 사용 | backend-env, recommendation-token, DB·Redis·Kafka·모델 연결 확인 |
| cart-worker | 별도 출력 없음 | 기존 Deployment 재사용 검토, 웹 이미지 동기화 | frontend-env와 실제 장바구니 쓰기 확인 |
| conversion-request-worker | 별도 출력 없음. Kafka 주소가 VM으로 고정 | 브로커 주소 외부화 | 인벤토리의 Kafka 3대와 토픽 대조 |
| cloudflared | AWS 대상 아님 | AWS 등록 목록에서 제외. 온프레미스 유지 | 독립 Envoy와 외부 진입 검증 |
| mlflow | 객체 저장소와 리전 변경 | S3·아티팩트 경로 반영 | mlflow-env, 메타데이터 DB, S3 읽기·쓰기 확인 |
| airflow | GitOps airflow-managed-dags와 #430 airflow-dag·airflow-training 소유권 차이. #430은 RustFS 백업 DAG 제거 | DAG 구성과 executor 템플릿 일치, AWS에서 RustFS 백업 제외, IAM 인증 반영 | airflow-login·airflow-metadata, DB·공유 PVC, 모델 접근 확인 |
| airflow-task-release | 기본 출력 없음. CLOUD_DAILY_IMAGE 지정 시 airflow-task 추가 | 별도 태스크 설정과 승인 digest 대조 | 태스크 ConfigMap 선행 준비와 마운트 확인 |
| spark | GitOps spark-nov-full은 Deployment. #430은 suspended SparkApplication과 별도 Python live-decision | 실시간 Spark와 Python의 이중 실행 방지 | 신규 클라우드의 Python 판정기는 빈 토픽에서 기동하고 별도 Spark 작업은 Operator·CRD·RBAC과 체크포인트 확인 후 시작 |
| delta | delta 출력은 delta-storage ConfigMap. 로더는 spark-operator 묶음에 있음 | 기존 delta-loader와 Operator 로더의 중복 실행 방지. S3A 적용 | delta-state, delta-storage, IAM 및 체크포인트 확인 |
| feedback | VM Kafka와 RustFS를 AWS 환경으로 치환 | feedback-bronze-1216 이름 매핑과 배포 파라미터 유지 검토 | 실행 설정 및 공유 경로 확인 |
| redis-consumer | #430은 복구 CronJob·RBAC. GitOps는 consumer와 watcher | AWS용 consumer·watcher를 유지하고 복구 리소스와 합쳐 검증 | Redis URL, Kafka, 실행 ConfigMap, 복구 도구와 delta-state 확인 |
| replay | 별도 출력 없음 | 템플릿으로 유지, 데이터 경로와 Kafka 입력 확인 | 최초 설치 중 Job 기동 금지 |
| day-close | 양쪽 모두 템플릿. #430은 내부 Job의 S3·인증 변환 | 저장소·Kafka·입력 설정 반영 | 템플릿 검증과 실행을 분리 |

추가로 prometheus-storage는 StorageClass와 PVC만 제공한다. Prometheus·Grafana·Metrics Server와 독립 Envoy는 현재 GitOps 14개 앱에 없다. #432가 초기 관리하고, EBS CSI와 IAM 등 선행 조건을 확인한다. #430 출력 외부 참조 중 live-cp-81e6d0ad1c, live-web-20261214-run, nov-full-20261212-run, redis-consumer-run, redis-db0-recovery-tool은 배포할 작업별로 존재 여부와 실행 ID를 확인한다. 실제 Secret 값은 저장소에 넣지 않는다.

## Jenkins 일곱 경로

| Jenkinsfile | 확인한 동작 | AWS 연동 시 처리 |
|---|---|---|
| frontend, backend, ml (3개) | config/check.sh, 서비스별 run-tests.sh, dispatcher/build-image.sh | 기존 빌드·검사 재사용. AWS 렌더링 검증을 별도 추가 |
| dispatcher | GitOps main 읽기, 소스 검사·이미지 게시와 후보 기록, team5-cd 호출 | dispatcher/ci.py의 apps 경로와 ownership 비교를 유지. AWS 별도 대상 매핑과 후보 구분 |
| dispatcher/rebuild | 격리 재빌드·복구 | 빌드 재사용. 재빌드가 양쪽 배포를 뜻하지 않도록 승격 분리 |
| argocd/config-review | 설정 검사, 승인, 재검증 및 main 반영 | config_review.py의 apps 경로 허용 규칙과 config_release.py 검증을 AWS에 맞춰 분리 |
| argocd | 승인·락·배포·복구·baseline | release.py의 main, apps 경로, default 목적지, 자동 동기화 조건과 rollout.py의 고정 SSH 대상 분리. operator_cd.py의 dev 원본 검사도 별도 대조 |

[release.py](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/fa85db6/infra/srcs/kubernetes/ci-cd/argocd/release.py#L180)와 [dispatcher/ci.py](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/fa85db6/infra/srcs/kubernetes/ci-cd/dispatcher/ci.py#L147)가 GitOps 소스를 엄격히 검사한다. 기존 gitops-main.yaml과 sources.yaml에 AWS 앱을 그대로 추가하면 기존 검사와 충돌할 수 있다. 별도 AWS 소유권 목록과 Application 목록을 대조하는 방식을 권장한다. 기존 Jenkins 승인·보호 조건을 완화하지 않는다. 공통 base를 참조하면 main 변경이 AWS에도 반영될 수 있으므로 최초 단계는 명시적 동기화 또는 승인된 커밋으로 제한한다. Jenkins 대상 분리 이전에는 기존 CD로 AWS를 제어하지 않는다.

## 구현 순서와 완료 기준

1. #432는 dev보다 CI/CD 구현이 오래되었다. 두 브랜치의 CI/CD 폴더에 145개 파일 차이가 있다. 기존 변경을 보존하고 필요한 최신 기준을 맞춘 뒤 진행한다. #430의 미커밋 파일은 독립 산출물로 취급한다.
2. GitOps에서 cloud 전용 경로와 소유권을 정의한다. frontend·backend를 먼저 렌더링해 승인 digest, VM 주소 잔존, Secret 참조, 독립 Envoy 라벨, 중복 리소스를 검사한다.
3. #432에서 DB·토픽·Secret·스토리지 준비 상태를 확인한다. Argo CD 설치와 저장소 읽기 권한을 준비하고 AWS 전용 Application만 등록한다. 클러스터 기본 DNS와 백엔드 주소가 default에 묶인 설정을 확인한다.
4. backend와 frontend 동기화 후 독립 Envoy의 HTTP 200, CloudFront 웹 요청과 장바구니, 모델 응답을 확인한다. 동일 Git 상태에서 재실행해 변경과 덮어쓰기가 없는지 확인한다.
5. 데이터·학습은 기존 실행 소유권, 토픽·볼륨·체크포인트까지 확인한 뒤 단계별로 인수한다. Jenkins에 AWS 배포 대상과 승인·복구 기록을 분리하고 온프레미스 회귀 검증 후 자동 동기화 범위를 확정한다.
