# On-Premises CI/CD

[통합 CI](dispatcher/Jenkinsfile)는 `dev` 변경을 한 번 감지하고 서비스별 검사와 이미지 빌드를 선택한다. 게시가 활성화되면 Docker Hub의 `seonghyeonjo2/final-project`에 게시하고 검증된 digest를 배포 후보로 저장한다. Argo CD 실행은 별도 단계로 분리한다.

GitOps 모드에서는 Jenkins CD가 승인된 변경을 GitOps main에 기록하고 Argo CD가 동기화한다. 기존 dev 직접 배포 모드는 GitOps 전환 대상과 혼용하지 않는다.

## 게시한 이미지 재사용과 수동 반영 대조

- CI는 이미지 전용 후보를 CI PVC의 `last-publication.json`에 보관한다. CD는 자동 트리거가 켜져 있고 대기 후보가 없을 때 미배포 목록 전체와 CI 성공 기록의 빌드 번호·커밋·digest가 일치해야 복원한다. 자료가 없거나 다른 빌드가 섞이면 기존 재검사 절차를 따른다.
- 대기 중 dev가 바뀌면 조상 관계와 변경 경로를 확인한다. 문서와 정리 정책 등 이미지에 영향이 없는 변경만 허용하고 새 승인을 요청한다. DAG, 배포 설정, 공통 코드, 미분류 변경, GitOps 기준 변경은 재사용을 제한한다.
- 서비스별 복구 기준은 기존 [소스 커밋, GitOps 커밋] 한 쌍 또는 검토된 쌍의 목록으로 등록한다. 두 쌍을 혼합할 수 없다. 대기·차단 사유는 분리해서 표시한다.
- 사전 검사 실패 후 별도로 반영한 서비스는 관리자가 GitOps 모드에서 CD_TRIGGER_ENABLED와 CD_APPLY_ENABLED를 모두 false로 두고 BASELINE_CD에 `manual-preview`를 지정해 대조한다. `cd-baseline.json`의 대상과 제외 사유를 검토하고 출력된 `manual-<SHA256>`을 다시 입력해야 기록한다. 후보와 성공 기록, GitOps 기준이 바뀌면 재검토한다.
- 기존 후보와 대조 결과는 CD PVC의 `manual-<빌드번호>.json`에 보관한다. 부분 반영 시 남은 이미지와 매니페스트는 계속 검토 대상으로 둔다. 이 작업은 서비스를 배포하거나 이전 실패를 성공으로 바꾸지 않는다.

[Spark Operator 전환 절차](../spark-operator/README.md)에 따라 컨트롤러와 두 앱의 최초 등록은 수동으로 진행한다. 기존 클러스터에서는 apps 폴더 전체를 다시 적용하지 않는다.

`CD_SPARK_PROFILE=operator`와 `CD_STREAM_ENABLED=true`를 함께 선택하면 CD가 같은 dev 커밋과 spark-stream digest로 두 앱의 후보를 다시 계산한다. 실제 변경에는 기존 `CD_APPLY_ENABLED=true`와 Jenkins 상위 작업 검사가 필요하다. 기존 판정·Delta Deployment는 제외하고, 피드백 등 다른 대상은 각자의 정책을 유지한다.

이미 등록된 `spark-decision`과 `spark-delta`가 모두 중지 상태이고 관련 파드가 없어야 한다. CD는 Argo CD의 디렉터리 원본을 같은 경로의 Kustomize 원본으로 전환해 앱별로 한 리소스만 렌더링한다. 이미지 외 명세 차이가 있으면 동기화를 차단한다. 실패 시 역순으로 이전 원본과 리비전을 복원하며, 실행 시작이나 설정 변경으로 복구가 불가능하면 잠금을 유지한다. `verified-suspended`는 중지 상태에서의 이미지 확인만 의미한다. 실제 실행 전환과 체크포인트 검증은 별도 절차로 진행한다.

기존 `spark`·`spark-nov-full`은 `spark-decision-operator`, `delta`는 `delta-loader-operator`와 대조한다. 배포와 복구 시 동기화 직전과 완료 후에도 확인한다. 해당 SparkApplication이 없거나 안전하게 중지돼 있고, 종료되지 않은 관련 파드가 없으며, 기존 Deployment의 목표 복제 수가 1이어야 한다. CRD 미설치·목록 조회 실패·권한 부족은 안전 확인 실패로 처리한다. CD 계정에는 default 네임스페이스의 SparkApplication과 Pod 목록 조회, Deployment 조회 권한이 필요하다.

이 검사는 Jenkins CD 경로에 적용된다. 수동 전환은 배포와 동시에 진행하지 않는다. 중지 해제, 복제 수 변경, 데이터·체크포인트 이동은 수행하지 않는다.

## 프론트·백엔드 소스 테스트

프론트는 결제 문구, 쇼핑몰 개편, 조회 발행기 복구·수신 확인·전송, 행동 실패 로그, 사진 검색·대화 조건, 영수증 추천과 카테고리 동시 조회를 DB 연결 전에 검사한다.
카테고리 이력은 임시 PostgreSQL에서 검사한다. 사진 픽셀 분석 3건은 NumPy·Pillow 환경에서 별도 검증한다.
[프론트](frontend/run-tests.sh)와 [백엔드](backend/run-tests.sh)는 서비스별로 실행할 모듈·클래스·메서드를 지정한다. 변경 감지 규칙에 포함된 파일도 실행 목록을 확인해야 한다. 각 그룹은 실행 건수가 0이거나 건너뛴 테스트가 있으면 실패한다.

| 구분 | 전체 단기 검사 | 별도 격리 환경이 필요한 검사 |
|---|---|---|
| Django | DB 없는 화면·구매 정책·장바구니 재시도, 임시 PostgreSQL의 계정·카탈로그·가격·잠금·구매 중복 방지, 임시 Redis를 쓰는 구매 재시도·장바구니 복원·재생 시계 | PostgreSQL 두 대를 쓰는 장애 전환, NumPy·Pillow가 필요한 사진 픽셀 분석 |
| FastAPI | 루프백 인증·추천·세션·과부하·지표, 모의 Redis 장애, 임시 PostgreSQL의 예측·피드백·쿠폰, 임시 Redis와 PostgreSQL을 쓰는 상품 상세 추천, 부하 결과 집계 | Kafka 구매 호환성, 관계 데이터가 준비된 PostgreSQL의 HTTP 전환, 실제 혼합 부하 |

[프론트 검사 파드](frontend/web-agent.yaml)와 [백엔드 검사 파드](backend/api-agent.yaml)는 각각 Redis를 `127.0.0.1:16379`에 띄운다. 각 파드 UID를 검사 클라이언트와 Redis의 연결 확인에 사용하며 별도 Jenkins 자격 증명이 필요하지 않다. 저장 파일과 AOF는 사용하지 않고 파드별 메모리 볼륨을 사용한다. 프론트는 구매 재시도·장바구니 복원·재생 시계에 DB 1·2·3을 각각 사용한다. 백엔드는 상품 상세 검사에 같은 파드의 PostgreSQL과 Redis DB 0을 사용한다. UID가 빠지거나 서비스가 준비되지 않으면 검사를 통과할 수 없다.

여러 환경을 한 파일에서 다루면 필요한 클래스만 선택한다. 예를 들어 `test_load_probe_local.ProbeReportTests`는 측정 함수를 대체해 결과만 확인한다. `test_conversion_pg_failover`는 재시도 정책과 지정된 DB 시나리오만 실행하며, 전체 장애 전환 시험에는 PostgreSQL 두 대가 필요하다. 공용 서비스 주소를 시험용으로 지정하지 않는다.

## ML 학습·재학습과 Airflow 소스 테스트

자동 검사에서 [ML 검사 스크립트](ml/run-tests.sh)는 추천 탐색, 구매 전환, 워커 등록 경계와 재생·재학습·일 마감 DAG를 검사한다. 다음 표는 전체 단기 검사 범위다. 모듈이나 그룹에서 실행 건수가 0이거나 건너뛴 시험이 있으면 실패한다.

| 변경 대상 | 실행 위치와 범위 |
|---|---|
| ML 또는 ML과 Airflow 동시 변경 | 서비스별 ML 단계에서 추천·평가·구매 전환·재학습의 각 `tests/test_*.py`와 아래 Airflow 그룹을 한 번씩 실행 |
| ML 없이 Airflow 본체·태스크 또는 일 마감 변경 | 공통 검사에서 `sh infra/srcs/kubernetes/ci-cd/ml/run-tests.sh --airflow-only`로 재생·재학습 요청, 일 배치, 자동화, VM 제어, 모델 버전 인증을 검사 |

`ml/rec_model/tests/test_postgres_relation_import.py`는 전용 DB를 생성·삭제하므로 별도 격리 PostgreSQL 통합 시험으로 분리한다. 일반 검사에는 `REC_POSTGRES_TEST_DSN`을 제공하지 않는다. Airflow 검사는 모의 의존성과 로컬 요청을 사용하며 실제 스케줄러에서 DAG를 실행하지 않는다.

## 데이터 파이프라인·Spark·Redis 검사

[데이터 검사 목록](dispatcher/data_checks.py)은 실행 환경별로 모듈 또는 클래스를 선택한다. 누락된 모듈, 빈 그룹, 실패, 건너뛴 검사가 있으면 해당 단계를 중단한다.

| 실행 단계 | 검사 범위 |
|---|---|
| Spark·판정·Redis 컨슈머·일 마감·데이터 파이프라인 공통 | 신뢰된 자동 CI에서는 [커밋별 데이터 검사](dispatcher/data_gate.py)가 오프라인 검사를 수행한다. 같은 HEAD에서 두 번 실행하지 않는다. 수동 전체 검사는 현재 체크아웃에서 실행한다. |
| 일 마감·Redis 컨슈머 | 일 마감 경계와 Redis 소비 지연을 해당 대상에 따라 별도로 검사한다. 모니터링 변경도 소비 지연을 검사한다. |
| Spark 스트리밍 이미지 빌드 후 | [smoke.sh](dispatcher/smoke.sh)가 검사 파일만 이미지 ID에 전달한다. 외부 네트워크 없이 내장 코드와 로컬 Spark·Delta로 피드백 연결·삭제, 중복 판정, 이벤트 버전, 복구·세션 계약을 검사한다. 테스트 파일만 변경하면 이미지 빌드와 이 단계는 실행하지 않는다. |
| Redis 컨슈머 이미지 빌드 후 | [전용 Redis 검사](dispatcher/redis-tests.sh)에서 온라인 상태 처리, 관심 상품 게시·복구, 워커 재시도와 커밋 순서, 저장 형식 복원, 세션 종료와 만료 시간을 확인한다. |
| 별도 격리 통합 검사 | Soda가 필요한 일 품질 열 호환성 클래스는 공통 CI에서 실행하지 않는다. `probe_bandit_redis.py`는 서버에 접속하는 수동 진단 도구다. |

Redis 컨슈머 이미지를 새로 빌드할 때는 기존 단기 검사와 1초 TTL 만료 검사를 유지한다. 워커 복구 사례는 같은 지표와 포트를 재등록하지 않도록 각각 새 Python 프로세스에서 실행한다. Kafka 입력은 모의 레코드다.

### Jenkins 검사 실행 방법

| 실행 | 검사 범위 | 게시 및 CD |
| --- | --- | --- |
| `team5-ci`에서 dev 변경 감지 | 웹·추천 API는 변경 대상으로 선정되면 각각 전체 소스 테스트 실행. ML·배포 도구는 핵심 검사 유지. 의존성 및 이미지 실행 검사 포함 | 통과한 서비스만 게시하고 기존 승인 절차로 전달 |
| `team5-ci` → 파라미터와 함께 빌드 → `FULL_TEST_ONLY`만 선택 | 현재 dev의 전체 단기 검사 및 11종 이미지 검사. 361초 검사 제외 | 게시·CD·성공 기록·Discord 알림 없음 |
| `team5-redis-ttl-test` → 지금 빌드 | 임시 Docker 데몬에서 같은 dev 원본으로 컨슈머를 빌드하고 격리 Redis에서 실제 361.01초 세션 유지·갱신 한 건만 실행 | 게시·CD·알림 없음 |

자동 CI에서 [검사 선택 코드](dispatcher/checks.py)는 인프라 변경 영역에 따라 공통 보호 검사 5개와 관련 검사를 합친다.
단일 영역 기준으로 Argo CD 10개, 빌드 11개, 설정 12개를 실행한다. 여러 영역이 바뀌면 중복을 제외하고 합친다.
Jenkins·dispatcher 변경이나 미분류 변경에는 대표 검사 18개를 실행한다. 미분류 변경의 게시·배포 제한은 유지한다.
서비스 변경만 있으면 인프라 회귀 검사를 생략한다. 서비스 검사, GitOps 검증과 [데이터 커밋별 검사](dispatcher/README.md)는 별도다.
세 디렉터리의 전체 회귀 검사는 `team5-ci`에서 `FULL_TEST_ONLY`로 실행한다.

CD의 [사전 검사](argocd/policy_checks.py)는 대상별로 필요한 증거만 사용한다.
같은 검사에서 웹과 API의 노드·파드 자원 목록은 한 번 읽고, 교체 여유 용량과 설정 충돌은 각각 판정한다.
파이프라인과 Redis의 잠금 범위가 겹치면 같은 Job·정책·파드 조회만 공유한다. 각 잠금의 작업 중 여부는 따로 확인한다.
잠금 획득 뒤와 동기화 직전에는 필요한 상태를 다시 읽는다. 승인, 소비 위치, 체크포인트, 복구 가능성, 배포·복구 뒤 기능 검사는 유지한다.

관리자는 `team5-redis-ttl-test`를 Pipeline script from SCM으로 한 번 등록한다. 팀 개발 저장소와 `*/dev`를 지정하고 Script Path는 [infra/srcs/kubernetes/ci-cd/dispatcher/redis-ttl/Jenkinsfile](dispatcher/redis-ttl/Jenkinsfile)로 설정한다. 예약·SCM 폴링·상위 잡 트리거를 설정하지 않는다. 사용자 직접 실행 이외의 원인은 거부한다. 수동 전체 검사는 변경 감지 기준을 보존하기 위해 팀 dev를 HTTPS로 별도 조회하므로 에이전트에서 해당 저장소를 읽을 수 있어야 한다. `FULL_REBUILD`는 게시 가능한 기존 옵션이다.

**데이터 삭제 주의**  시험은 DB 0·1·14·15의 키를 삭제할 수 있다. `redis-tests.sh`가 digest로 고정한 임시 Redis를 외부 네트워크 없이 시작하고 포트 공개 없이 검사 컨테이너와 루프백만 공유한다. 인스턴스 실행 ID가 일치한 뒤에만 검사 주소를 설정한다. 외부 Redis 주소를 전달하지 않는다. Redis는 메모리에만 기록하고 종료 시 정리한다. 검사 실패는 게시를 차단한다.

새로운 `data-pipeline/tests/test_*.py`는 실행 환경에 맞는 테스트 목록에 등록한다. 테스트 파일 변경으로 서비스 이미지를 새로 만들지 않는지 [회귀 시험](dispatcher/tests/test_ci.py)에서 확인한다.

## 배포 설정 검사

체크아웃 직후 [서비스 설정 검사](config/README.md)를 통과해야 이미지 빌드로 넘어간다. 프론트·백엔드 일반 설정은 Kustomize에서 생성하고, 외부 Secret은 참조와 키 이름만 관리한다. 기존 실행을 이어갈 때에는 샘플과 실행별 ConfigMap을 구분한다.

배포 전 [이미지와 실행 설정 대조 기록](config/versions.md)에서 이미지에 포함된 코드와 실행별 마운트가 다른 서비스를 확인한다.

## Jenkins 준비

1. `k8s-02`에 UID·GID 1000으로 쓸 수 있는 `/var/lib/jenkins-ci`를 준비한다. `jenkins-home`은 이 노드에 연결된 10Gi 로컬 볼륨이다.
2. `ci-cd` 네임스페이스에 `jenkins-admin` Secret의 `password` 키를 준비한다. 비밀번호와 개인키는 Git에 저장하지 않는다.
3. 저장소 루트에서 아래 명령을 실행하고 [Jenkins](http://127.0.0.1:8088)에 접속한다.

```sh
kubectl apply -f infra/srcs/kubernetes/ci-cd/jenkins.yaml
kubectl -n ci-cd rollout status deployment/jenkins
kubectl -n ci-cd port-forward svc/jenkins 8088:8080
```

[설치 YAML](jenkins.yaml)의 플러그인 목록은 파드 시작 시 `install-plugins`가 읽는다. 기존 설치에서 목록만 변경하면 실행 중인 파드는 유지된다. 진행 중인 빌드가 끝난 뒤 컨트롤러를 재시작하고 설치 로그를 확인한다.

## Jenkins 잡과 이미지

1. 통합 CI용 **Pipeline script from SCM** 잡 하나에 저장소 `https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git`, 브랜치 `*/dev`, Script Path `infra/srcs/kubernetes/ci-cd/dispatcher/Jenkinsfile`을 설정한다. shallow clone은 끈다. 신뢰하는 브랜치만 빌드한다.
2. 기존 잡에 따로 지정한 Poll SCM과 자동 실행 트리거를 확인하고 전환 시 중복을 해제한다. [프론트](frontend/Jenkinsfile)·[백엔드](backend/Jenkinsfile)·[ML](ml/Jenkinsfile) 파일은 수동 검사와 로컬 이미지 빌드만 수행한다. 기존 잡에 저장된 트리거는 파일 수정만으로 즉시 반영되지 않는다.
3. `onprem` 클라우드에서 파드를 순차 실행한다. 11월 재현용 베이스 이미지와 [API·ML 비교용 이미지](dispatcher/README.md#api와-학습-모델-호환성)를 받는 `dockerhub-pull`은 읽기 전용 계정과 토큰으로 등록한다. 게시할 때만 별도 `dockerhub-push`가 필요하다. 두 자격 증명 모두 Jenkins의 Username with password 형식을 사용한다.
4. 첫 수동 실행으로 기준점을 만든 후 2분마다 변경을 확인한다. 게시 기본값은 꺼짐이다. 게시를 허용한 환경에서만 `CI_PUBLISH_ENABLED=true`를 설정하고 첫 전체 게시에는 `FULL_REBUILD`를 사용한다. 소스 브랜치에 이 파일들이 병합되어 있어야 한다.

[검사 범위와 실패 처리](dispatcher/README.md) · [빌드 대상 11종](build/README.md)

## 서비스별 CD

[CD Jenkinsfile](argocd/Jenkinsfile)은 [후보 해석기](argocd/release.py)로 CI가 기록한 커밋과 이미지 digest를 검사한다. Docker Hub에서 최신 태그를 다시 고르지 않는다.

### 잡 연결

1. 위의 통합 CI 잡 이름을 `team5-ci`로 지정한다. 별도 잡 `team5-cd`도 같은 저장소의 `*/dev`를 사용하고 Script Path를 `infra/srcs/kubernetes/ci-cd/argocd/Jenkinsfile`로 지정한다. CD 잡에는 Poll SCM을 설정하지 않는다.
2. CI에서 `CI_PUBLISH_ENABLED=true`로 게시에 성공하고 `CD_TRIGGER_ENABLED=true`인 경우에만 보관한 `.ci-results/candidate.json`을 `CANDIDATE_JSON`으로 전달한다. CI는 CD 완료를 기다리지 않는다. Jenkins의 Pipeline Build Step 플러그인이 필요하다.
3. CD는 체크아웃의 HEAD가 후보 커밋과 같을 때만 `.ci-results/plan.json`을 생성하고 보관한다. 기본값에서는 여기서 끝난다. `dev`가 앞서 갔다면 두 커밋을 섞지 말고 미배포분을 포함해 후보를 다시 만든다. 자동 전달을 끈 기간이나 CD 실패 후에는 CI 성공 기준이 앞서갈 수 있으므로 누락된 변경을 확인하고 필요하면 `FULL_REBUILD`를 사용한다.
4. 실제 배포하려면 CD 잡에만 `CD_APPLY_ENABLED=true`를 설정한다. 일반 배포와 GitOps 설정 배포는 같은 SSH 자격 증명을 사용한다. 두 잡의 구성·Replay 권한과 배포 키 접근 권한을 별도로 제한한다. 비밀 값은 후보에 넣지 않는다.

[일반 배포](argocd/Jenkinsfile)와 [GitOps 설정 배포](argocd/config-review/Jenkinsfile)의 배포 단계에서만 아래 자격 증명을 연결한다.

| Jenkins 자격 증명 ID | 종류 | 배포 스크립트 입력 |
|---|---|---|
| `argocd-deploy-ssh` | SSH Username with private key | `ARGO_SSH_USER`, `ARGO_SSH_KEY` |
| `argocd-deploy-known-hosts` | Secret file | `ARGO_SSH_HOST_KEYS` |

CI와 재빌드 잡에는 두 자격 증명을 연결하지 않는다. SSH 계정의 명령 실행 범위와 Kubernetes 권한은 별도로 관리한다.

세 스위치는 기본적으로 꺼져 있다. 아래 명령은 같은 커밋의 체크아웃과 [파이썬 의존성](dispatcher/requirements.txt)을 사용해 SSH 접속 없이 계획만 출력한다.

```sh
python3 infra/srcs/kubernetes/ci-cd/argocd/release.py .ci-results/candidate.json
```

### GitOps 전환 중 자동 배포 범위

`CD_GITOPS_ENABLED=true`일 때 Jenkins CI와 CD에 동일한 `CD_GITOPS_IMAGE_APPS`를 설정한다. 쉼표로 구분한 **전체 허용 목록**으로 기본 목록을 대체한다. 예를 들어 `frontend,backend,cart-worker`는 세 앱만 선택한다. 미지정 시 기본 목록은 frontend, backend, feedback-bronze-1216이다. 빈 값, 중복, 미등록 이름, 와일드카드는 오류로 처리한다. CI 검사·게시 기록은 유지한다.

| 허용할 수 있는 앱 이름 | 배포 조건 |
|---|---|
| frontend, backend | 롤링 교체, 가용 파드, 설정 충돌과 여유 자원 검사 |
| cart-worker, conversion-request-worker | 단일 파드, Recreate, 종료 유예와 처리 완료 응답 확인 |
| airflow | 공용 본체·승인된 DAG·ML 학습 이미지(airflow-worker-release)를 함께 보호. 실행 및 재학습 상태 확인 |
| airflow-task-release, replay, day-close | 다음 실행 템플릿만 변경. 기존 작업·입력 및 외부 설정 검사 |
| mlflow | 실험 기록 작업이 끝날 때까지 대기 |
| redis-consumer, spark-nov-full, delta, feedback-bronze-1216 | 별도 CD_STREAM_ENABLED=true 및 서비스별 실행·체크포인트 보호 조건 필수. 정지된 드라이버는 자동 기동하지 않는다. |

Cloudflare와 Spark Operator는 이미지 자동 배포에서 제외한다. 기존 별도 승인 설정 변경 잡의 범위는 확대하지 않는다. `CD_BACKEND_ONLY_REVISION`을 지정하면 허용 목록에 backend가 있어야 하며 해당 커밋의 backend만 선택한다. ML 학습 이미지 별칭은 직접 등록하지 않는다. `airflow`를 허용하면 공용 학습 이미지도 대상이 된다.

대상 추가 전 GitOps main 전환, 실제 앱 동기화, 최초 성공 기록과 복구 근거를 확인한다. CI·CD의 허용 목록, 백엔드 전용 커밋, 스트리밍 활성화 여부는 `dispatcher/preflight.py`에서 대조한다. 유효 대상이 바뀌면 대기 후보의 기존 승인을 재사용하지 않는다. 승인·잠금·실행 상태·복구 사전 검사는 그대로 유지한다. 공유 이미지의 소비자 중 제외된 앱은 승인 요청과 CD 성공 기록에 넣지 않는다.

### 서비스별 마지막 성공 버전

[성공 기록 모듈](dispatcher/success.py)은 CI와 CD를 서로 다른 PVC의 `/var/lib/team5-success/success.json`에 저장한다. Jenkins의 `ci-success.json`과 `cd-success.json` 산출물에서 같은 서비스 이름으로 비교할 수 있다. 이미지 기록에는 40자리 Git 커밋, 태그와 digest가 포함된 이미지 주소, SHA-256 digest, 해당 잡의 빌드 번호, UTC 기록 시각을 남긴다.

| 구분 | 갱신 조건 | 유지 조건 |
|---|---|---|
| CI | 신뢰된 dev에서 검사와 게시를 마치고 모든 이미지의 digest를 확인한 배포 후보를 생성한 경우 | 검사 전용, 실패, 게시 생략, 변경 대상에서 제외 |
| CD | 최종 GitOps 버전에서 검증된 대상의 이미지가 계획과 일치하고 잠금 정리가 완료된 경우 | 승인 대기, 배포 생략, 보류, 부분 실패, 복구, 중지 상태의 Operator 이미지 준비 |

하나의 이미지를 공유해도 `frontend`와 `cart-worker`는 따로 관리한다. `airflow`와 `airflow-worker-release`도 분리한다. 템플릿의 성공은 다음 작업에 사용할 이미지 검증을 의미한다. 설정만 배포한 경우 CD 커밋은 배포 설정의 리비전이고 digest는 실제 확인한 이미지 기준이다. CI는 게시 성공 시점에 기록하므로 이후 CD 호출이 실패해도 게시 이력은 유지한다. 기존 변경 감지 기준인 `GIT_PREVIOUS_SUCCESSFUL_COMMIT`은 그대로 사용한다.

### 최초 CD 이미지 기준 등록

기존 배포를 인수할 때만 [초기화 검사](argocd/baseline.py)를 쓴다. 최초 기록은 배포 당시의 승인, HTTP 응답, 데이터 처리 성공을 증명하지 않는다. 일반 배포에는 입력을 비워 둔다.

1. GitOps main 전환 및 제어 파일 검토 후 CI와 설정 변경이 없는 시간에 진행한다. team5-cd에서 `CD_GITOPS_ENABLED=true`, `CD_TRIGGER_ENABLED=false`, `CD_APPLY_ENABLED=false`를 확인한다. CD PVC에 성공 또는 대기 파일이 있으면 중단한다. 기존 파일은 지우지 않는다.
2. admin이 dev 기반 team5-cd를 다른 후보 입력 없이 `BASELINE_CD=preview`로 직접 실행한다. 제어 파일 검토값, 읽기 전용 CI PVC, GitOps 읽기 자격 및 기존 SSH 조회 권한이 필요하다. `cd-baseline.json`에서 dev, GitOps 커밋, 서비스별 이미지와 제외 대상을 확인한다. 0건이면 등록할 수 없다.
3. CI 게시 이력, main 렌더링 결과 및 Synced / Healthy 앱의 Deployment와 파드 imageID가 일치해야 한다. 학습·Job 템플릿은 다음 실행용 ConfigMap 기준이다. 스트리밍, 미게시 변경, DAG, 불일치 및 조회 불가 대상은 기록하지 않는다. 누락된 이미지에는 기존 재검사 정책을 적용한다.
4. 검토한 보고서의 `sha256` 값을 같은 파라미터로 직접 입력하면 다시 조회한다. 결과가 같을 때만 CD PVC에 최초 기록을 작성한다. 이후 일반 배포가 해당 서비스 기록을 갱신한다. `baseline`에는 GitOps 커밋, CI 빌드 번호와 앱 UID를 보존하며 최상위 서비스 빌드 번호는 CD 잡 기준이다. 초기화 경로는 동기화, 파드 내부 명령, Discord 발송, Git 쓰기를 하지 않는다.

#### 프론트·백엔드 운영 이미지 인수

첫 자동 배포를 백엔드로 한정할 때는 Jenkins에서 CI와 CD에 같은 `CD_BACKEND_ONLY_REVISION`을 지정한다. 값은 검토한 최신 dev의 40자리 커밋 SHA다. GitOps 이미지 배포에만 적용되며 해당 커밋의 API 이미지 전체가 대상이다. 다른 서비스는 CI 게시 기록을 유지한다. 새 dev 커밋이 들어오면 범위를 다시 검토한다. 제한을 해제하면 미배포 프론트도 재검사될 수 있으므로 대기 후보와 최초 등록 내역을 먼저 확인한다. 기존 승인과 복구 검사는 그대로 적용한다.

두 서비스의 운영 이미지가 최근 CI 게시본과 다르면 기존 1단계 조건에서 관리자만 `BASELINE_CD=web-preview`를 실행한다. 두 앱이 모두 보호된 GitOps main에서 `Synced / Healthy`이고, 렌더링한 이미지가 Deployment 및 모든 활성 파드의 컨테이너·초기화 컨테이너와 일치해야 한다. 이미지 태그의 짧은 커밋을 유일한 전체 커밋으로 확인하고 dev 이력과 대조한다. 확인할 수 없는 이미지, 미게시 상태, 분기된 이력 또는 같은 커밋의 다른 digest가 있으면 둘 다 기록하지 않는다.

`cd-baseline.json`의 두 이미지와 `baseline.compared_ci`를 검토한 뒤 동일한 잡의 `BASELINE_CD`에 보고서의 `approval` 값(`web-<sha256>`)을 넣는다. dev, GitOps main, CI 기록 또는 앱 식별자가 바뀌면 새로 미리 본다. 성공 시 기존 CD 성공 볼륨에 두 건만 최초 기록하고 CI 볼륨은 읽기만 한다. `baseline.source=gitops-live`는 확인 시점의 운영 기준이다. `compared_ci.build`는 비교한 CI 기록이며 해당 이미지를 게시했다는 증빙으로 쓰지 않는다. `relation=pending`이면 인수 시점보다 이른 CI 기록도 새 미배포 후보로 유지한다. `older`는 운영 이미지보다 앞선 CI 기록이고 `identical`은 동일한 이미지다. 다른 서비스의 미배포 후보는 그대로 남으므로 실제 배포 활성화 전에 허용 범위를 확인한다.

### 성공 버전 수동 선택

두 작업 모두 `*/dev` 전체 이력을 체크아웃하고 [서비스 목록](dispatcher/services.yaml)의 배포 대상 하나를 입력한다. 예를 들어 장바구니는 `cart-worker`, 학습 파드는 `airflow-worker-release`를 쓴다. Jenkins의 `admin`이 직접 실행한다. 성공 기록이 없거나 해당 커밋이 현재 dev 이력에 없으면 중단한다.

- **재빌드** — 별도 잡 `team5-rebuild`에 [재빌드 Jenkinsfile](dispatcher/rebuild/Jenkinsfile)을 지정하고 `SERVICE`를 입력한다. [읽기 전용 에이전트](dispatcher/rebuild/agent.yaml)가 CI 성공 커밋을 추출한다. 임시 Docker에서 해당 소스를 빌드하고 이미지 실행 검사를 수행한다. 원래 게시한 digest와 새 로컬 이미지 ID는 서로 다른 값이다. `rebuild.json`과 `local-image-id`만 보관하고 이미지는 파드 종료 시 사라진다. 전체 CI 재실행, 게시, 배포 및 성공 기록 갱신은 하지 않는다.
- **재배포** — 기존 `team5-cd`에서 `CD_REDEPLOY_ENABLED=true`를 별도로 허용하고 `CANDIDATE_JSON`을 비운 채 `REDEPLOY_SERVICE`를 입력한다. `CD_APPLY_ENABLED`가 꺼져 있으면 계획만 만든다. [버전 선택기](dispatcher/recovery.py)가 마지막 CD 성공 기록의 SHA 태그와 digest를 재확인한다. 현재 dev 설정으로 해당 Application을 동기화하므로 공유 설정 변경도 반영될 수 있다. Git 전체를 이전 시점으로 되돌리거나 이미 같은 이미지의 파드를 강제로 재시작하지 않는다. 기존 스트리밍 보호와 재학습 검사를 유지한다. 성공 시 CD 커밋은 이번 설정 리비전으로 갱신한다.

운영 준비 시 `k8s-02`에서 UID·GID 1000이 쓸 수 있도록 `/var/lib/team5-ci-success`와 `/var/lib/team5-cd-success`를 각각 준비한다. [전용 PV·PVC](dispatcher/success-volumes.yaml)를 별도로 등록하고 두 PVC가 Bound인지 확인한 후 통합 잡을 사용한다. 로컬 볼륨은 노드에 종속되며 Jenkins 홈과 분리된다. CI는 [성공 기록 에이전트](dispatcher/ci-success-agent.yaml)의 Python 컨테이너에 CI 볼륨을 명시적으로 연결한다. 게시 전에 마운트와 기록 볼륨을 확인하고, 게시 결과 수집 시 같은 PVC에 성공 기록을 저장한다. [CD 에이전트](dispatcher/cd-agent.yaml)는 계획 단계부터 CD 볼륨이 필요하다.

기존 빌드를 소급해서 채우지 않는다. 첫 성공 전에는 해당 서비스 기록이 없다. 파일이 손상되거나 빌드 번호가 이전 기록보다 작거나 같으면 덮어쓰지 않는다. 잡 재생성 시 빌드 번호를 보존해야 한다. CD가 성공한 직후 저장에 실패하면 이전 기록과 실제 배포가 다를 수 있다. 이때 `deployment.jsonl`과 실제 이미지 digest를 대조하고 원인을 해결한 뒤 다시 검증한다.

### 대기 후보 재검사

`CD_APPLY_ENABLED=true`와 `CD_RECHECK_ENABLED=true`이면 `team5-cd`가 기존 CD PVC에 후보를 기록하고 약 5분마다 다시 확인한다. 재검사 에이전트가 중단돼도 배포 시작 전에는 같은 후보를 다시 읽을 수 있다. 후보의 커밋보다 최신 `dev`가 있으면 보존한 이미지·설정 대상을 `team5-ci`에 비동기로 돌려보낸다. 동일한 재검증 요청은 15분 간격으로 제한한다. 최신 커밋의 CI와 기존 게시·CD 전달 플래그가 정상 동작해야 다시 배포할 수 있다.

새 커밋에는 기존 Discord 승인이 이어지지 않는다. 동일 커밋은 후보와 계획이 같고 승인 시간이 유효한 경우에만 기존 승인을 사용한다. 배포 시작 이후 결과가 확인되지 않으면 PVC 기록을 보존하고 자동 재적용을 중단한다. 이때 감사 로그와 실제 배포 상태를 대조해 복구 여부를 결정한다.

### 배포 대상과 보류 조건

| 이미지 역할 | Application | 적용 범위 |
| --- | --- | --- |
| `web` | frontend, cart-worker | 정적 파일 복사, Django와 장바구니 워커에 같은 digest 사용 |
| `api` | backend | FastAPI 전용 |
| conversion-worker | conversion-request-worker | Dockerfile.worker 전용 이미지. 파티션 재할당·drain 시험과 격리된 이미지 import 검사를 통과한 뒤 게시 |
| `mlflow` | mlflow | MLflow 서버 |
| `airflow-control`, `ml-train` | airflow | 본체 또는 학습 파드 설정을 선택해 한 번에 동기화 |
| `airflow-task` | airflow-task-release | 다음 일 배치 제어 파드의 템플릿. 이미지 없는 설정 변경은 보류 |
| `daily-batch`, `data06` | day-close, replay | 각각 `day-close-template`, `replay-template` ConfigMap에 Job 명세만 기록 |
| `data06` | redis-consumer | 컨슈머와 복구 감시기 (보호 조건 적용) |
| `spark-stream` | spark, delta, feedback-bronze-1216 | 일반 판정과 Delta, #343 파일이 있을 때 피드백 적재 (보호 조건 적용) |
| `spark-decision` | spark-nov-full | 11월 전체 재생용 판정 (보호 조건 적용) |

- Jenkins 직접 동기화 환경은 Argo CD와 CRD를 준비한 후 [일반 앱](argocd/apps/)을 검토해 등록한다. 기존 앱은 현재 이미지 패치를 보존한다. 자동 동기화는 켜지 않는다. 특히 `airflow-task-release`는 검증한 이미지로 패치하기 전에 자리표시자가 있는 템플릿을 동기화하지 않는다.
- [스트리밍 앱](argocd/pending/)은 일반 앱과 별도로 관리한다. 두 Spark 판정 앱은 같은 Deployment를 소유하므로 하나만 등록한다. #343의 배포 파일이 커밋에 포함된 경우에만 피드백 앱을 사용한다.
- CD는 재생·일 배치 템플릿만 갱신한다. [실행기 연결과 복구 절차](../../../docs/kubernetes/release.md)를 확인한다. `manual_manifests`는 별도 검토한다.
- Airflow 최초 전환은 [일 배치 제어 파드 준비 순서](dispatcher/README.md#일-배치-제어-이미지)를 따른다. [재학습 보호](config/README.md#재학습-중-ml-이미지-교체-보류)를 위해 두 DAG와 공유 볼륨을 먼저 준비한다. 재학습 중에는 대기하고, 본체만 바꿀 때 기존 학습 릴리스가 바뀔 수 있으면 중단한다.

### 스트리밍 배포 보호

기본값은 `hold-stream`이다. 설정만 바뀐 경우에도 자동으로 동기화하지 않는다. 기존 실행을 이어가는 이미지 교체만 지원한다. 초기 설치, 실행 변경, 체크포인트 이관, Redis 복구 세대 변경은 별도 작업이다.

| CD 잡 설정 | 용도 |
| --- | --- |
| `CD_STREAM_ENABLED=true` | 검증된 이미지가 있는 앱을 `guarded`로 계획한다. 실제 적용에는 `CD_APPLY_ENABLED=true`도 필요하다. |
| `CD_STREAM_RUN_ID` | Spark·Delta 실행 ID. 전용 재생 ID가 없으면 Redis·재생기·일 마감도 이 값을 사용한다. 피드백은 `feedback-bronze-1216`으로 고정한다. |
| `CD_REPLAY_RUN_ID` | 선택 사항. Redis 컨슈머와 재생·일 마감 실행 검사의 승인 ID다. 전용 ID는 영문 소문자와 숫자, 내부 하이픈을 허용하며 1~50자다. 재생 실행기가 예약한 `base`, `current`, `nov-full-20261212`, `redis-consumer`는 사용할 수 없다. 변경하면 대기 후보의 승인 설정을 다시 검토한다. |
| `CD_SPARK_PROFILE` | 기본은 `spark`다. 11월 전체 재생용 `spark-nov-full`을 선택하면 일반 판정은 건너뛴다. `operator`는 중지된 두 SparkApplication의 이미지 준비 전용이다. |

1. 먼저 [실행 중인 컨테이너의 검사 코드](argocd/stream_probe.py)가 읽을 수 있는 상태인지 확인한다. CD 계정은 Deployment·Job·ConfigMap 조회와 해당 파드의 `exec` 권한이 필요하다. `exec`는 명령을 실행할 수 있는 권한이므로 신뢰하는 CD 잡으로 접근을 제한한다.
2. [검사기](argocd/stream_guard.py)는 실행 중인 재생·일 마감·Redis 복구 Job, 단일 작성자 상태, 사용 중인 명령·볼륨·환경 설정과 대상 명세를 확인한다. 일시정지됐어도 끝나지 않은 재생 Job이 있으면 보류한다. 여러 파드로 운영 중인 컨슈머도 자동으로 축소하지 않고 중단한다.
3. Spark와 Delta는 `/state/split/<실행 ID>`, 피드백은 `/state/feedback/<실행 ID>`의 `*.location.json`을 확인한다. S3A 경로와 일치해야 하며 Java와 Hadoop FsShell로 읽은 쿼리 ID, 완료 배치와 대응하는 오프셋 로그가 필요하다. Redis 컨슈머는 `<실행 ID>-redis-group`의 모든 파티션에 Kafka 보존 범위 내 커밋이 있어야 한다. 구독·오프셋 초기화·커밋은 수행하지 않는다.
4. 배포 전 전체 대상, 앱 패치 후 동기화 직전, 동기화 후에 검사한다. 쿼리 ID·파티션 구성·실행 설정이 바뀌거나 처리 위치가 후퇴하면 다음 단계로 진행하지 않는다. 동기화 범위는 대상 Deployment로 제한한다. Redis 컨슈머는 복구 감시기를 함께 교체하므로 해당 설정과 외부 마운트가 먼저 준비돼 있어야 한다.
5. 직접 동기화 앱은 자동 동기화를 끈다. GitOps로 전환한 앱은 아래 배포 방식에 따른다. 일괄 배포는 [잠금 정책](argocd/release-lock.yaml)을 먼저 검사한다. 잠금 대상 외의 실행기는 별도 조율이 필요하다.

### 배포와 복구

[컨테이너 정책](argocd/container-policy.json)은 Django와 정적 파일 복사의 웹 이미지, FastAPI의 API 이미지를 배포 후보와 대조한다. 설정만 배포하면 Argo CD 렌더링에 남아 있는 기존 이미지 오버라이드를 검증한다. Nginx와 Envoy는 렌더링된 각자의 SHA-256 digest를 사용한다. 파드의 실제 이미지 digest와 Ready 상태를 확인하고 정적 파일 복사는 종료 코드 0을 확인한다. Envoy가 Git Deployment에 추가되면 실제 파드에도 있어야 한다. 웹과 추천 API는 배포 전에 기존 파드의 이미지와 ConfigMap 복구 정보를 기록한다. Argo CD 상태와 파드 준비 상태는 계속 확인한다. 파드 내부 검사 대상에만 SSH 검사 명령 허용 여부를 확인한다.

배포 전에는 기존 웹과 추천 API의 기능을 호출하지 않는다. 배포 후와 복구 후에는 웹 파드마다 상품 목록·상세·CSS와 결제 테이블을 검사한다. 추천 API는 모델 정보와 홈·상세 추천 응답을 확인한다.
장바구니 워커는 종료 준비 상태, Redis 연결과 미처리 작업을 확인한다. 배포 후와 복구 후에는 모든 API 파드의 추천·구매 전환 모델 버전과 해시가 일치하는지 확인한다. 기존 모델 정보가 없는 새 복구 기록으로는 배포 전후 모델이 동일한지 판단할 수 없다. 이전 형식의 기록에 모델 정보가 있으면 비교를 유지한다.

배포·복구 후 [파드 내부 검사](argocd/service_probe.py)는 웹·추천 API 조회가 요청당 30초를 초과하거나 연결 오류, 응답 중단 또는 HTTP 408·429·500·502·503·504로 실패할 때 해당 요청만 다시 보낸다.
파드 하나를 한 번 검사하는 동안 전체 조회가 재시도 3회를 공유한다. 첫 실패부터 5초, 10초, 20초를 차례로 기다린다. 한 요청은 최초 시도 포함 최대 4회다. 추가 대기 합계 35초에 개별 HTTP 요청 시간과 SSH 연결·배포 상태 재확인 시간은 포함하지 않는다.
반환 내용 오류와 결과를 저장하는 구매 전환 예측에는 이 재시도를 적용하지 않는다. 한 요청이 네 번 모두 시간 초과되면 대기를 포함해 약 155초 후 해당 배포 단위의 이전 버전을 복구한다. 이는 파드 전체의 제한 시간이 아니다. 복구 검증도 실패하면 반복 복구하지 않고 수동 확인 대상으로 기록한다.

운영 적용 전에는 [SSH 검사 정책](argocd/probe_policy.py)의 검토 절차에 따라 서버의 신뢰본과 허용 해시를 새 검사 파일의 LF 기준 SHA-256과 맞춘다. SSH 명령 거부는 파드 내부 재시도 대상에 포함되지 않는다.
파드 기능 검사 명령의 SSH 응답이 끊기면 실행 여부를 알 수 없으므로 명령을 다시 보내지 않는다. 파드 준비 상태와 조회용 SSH 전송은 기능 검사를 시작하기 전에만 다시 확인한다. 복구 후와 부분 복구 커밋에서 수행하는 검증은 별도 검사다.

### 서비스별 CD 기록과 SSH 검사 파일 준비

Jenkins는 기존 배포 로그와 함께 [결과 요약](argocd/deployment_report.py)을 `.ci-results/service-results.json`으로 보관한다.
CD 번호, 기준 커밋 SHA와 서비스별 검증·복구 시각(KST)을 기록한다. 시각은 Jenkins가 각 서비스의 검증을 마친 때를 가리킨다.
배포 완료와 성공 기록을 확인한 대상만 배포 성공으로 집계한다. 복구·보류·변경 없음·수동 확인은 구별한다. 기존 Discord 결과 카드에는 같은 실행 번호와 커밋을 가진 요약의 시각만 추가한다.

저장소 루트에서 빈 출력 경로를 지정해 검사 파일과 LF 기준 SHA-256 목록을 로컬에서 준비할 수 있다.

```sh
python3 -B infra/srcs/kubernetes/ci-cd/argocd/probe_policy.py --review-only .ci-results/11-204
```

검토용 폴더에는 서버 제한기나 설치 명령이 없다. 실제 반영 전에는 `manifest.json`을 운영 신뢰본과 대조하고, 검토한 제한기 원본으로 기존 `probe_policy.py <원본> <새 출력 경로>`를 실행해 변경 범위를 확인한다.
운영 제한기의 형태가 다르거나 다른 검사 파일도 예상과 다르면 기존 허용 목록을 덮어쓰지 않는다.

### 워커 장애 대응 배포 (#345)

프론트·백엔드의 ConfigMap, Headless Service, PDB 변경과 Kustomize가 준비된 cloudflared 경로는 이미지 없이 배포 후보를 만들 수 있다. Jenkins의 게시와 CD 실행 조건은 기존 설정을 따른다. Argo CD는 대상 커밋의 전체 Application을 동기화하며 현재 이미지 오버라이드를 보존한다. 배포 검증은 Argo CD가 렌더링한 Deployment의 컨테이너 이미지와 실제 파드의 digest·Ready 상태를 비교한다. 프론트 카탈로그와 백엔드 모델·추천 검증도 계속 실행한다.

[cloudflared Application](argocd/apps/cloudflared.yaml)은 `dev`의 Kustomize 경로를 사용한다. Kustomization이 준비되기 전에는 계획에서 수동 검토로 남긴다. 처음 연결할 때는 기존 터널 리소스의 소유권을 확인하고, 승인받은 첫 동기화로 이력을 남긴 뒤 CD 흐름에 포함한다. cloudflared와 Envoy의 외부 이미지 digest는 배포 로그에서 확인한다. 팀 이미지 게시 기록에는 넣지 않는다. 터널 자동 복구는 기존 운영 정책의 `CD_RECOVERY_PAIRS`를 따른다. 터널 파드 Ready 확인과 공개 주소 장애 전환 시험은 별도로 기록한다.

`#345` 변경을 합칠 때 기존 ClusterIP와 HPA를 유지하고 Deployment에 고정 복제본 수를 넣지 않는다. 프론트·백엔드의 런타임 ConfigMap, 롤링 업데이트 설정, 종료 훅과 Envoy·Headless·PDB 변경을 함께 렌더링해 확인한다. 생성 ConfigMap의 보존과 복구 검사는 11-29 절을 따른다.

[일괄 배포](argocd/rollout.py)는 기존 버전과 앱 설정을 보관하고 각 동기화 후 파드와 서비스 응답을 검사한다. 실패 시 후속 배포를 중지하고 복구 가능한 앱부터 역순으로 복원한다. [전제 조건과 수동 복구 기준](../../../docs/kubernetes/release.md)을 먼저 확인한다.

기존 단일 이미지 인터페이스는 `frontend`, `backend`, `airflow`의 학습 이미지에만 사용할 수 있다. 워커가 함께 바뀌는 배포는 `--release`를 사용한다.

후보의 대상과 커밋, 저장소와 역할, 64자리 SHA-256을 검사한다. CI가 게시한 `태그@sha256:…`를 그대로 전달하며 태그만 있는 입력은 거절한다. 직접 주소를 넘기는 `deploy-image.sh <Application> <전체 이미지 주소>` 방식은 후보 파일과 커밋을 대조할 수 없으므로 검증된 기록을 사용한다.

ML 배포는 [Airflow 동기화 범위](config/README.md#airflow-동기화-범위)를 먼저 확인한다. 기존 비교 예외와 중복 패치가 남아 있으면 해당 릴리스는 중단된다.

CD 에이전트에는 Python 3과 SSH 클라이언트가 필요하다. Application의 `dev` 원본과 리소스 버전을 확인한 뒤 Kustomize 패치를 변경한다. 프론트·백엔드는 기존에 같은 역할에 지정된 이미지 재정의 한 건만 함께 제거한다. 중복되거나 형식이 다르면 중단한다. 컨테이너 순서가 바뀌면 이름 검사에서 렌더링이 실패하므로 [패치 대상](argocd/image_release.py)도 함께 갱신한다.

배포 전에 기존 이미지와 커밋을 기록한다. 배포 후에는 Jenkins 로그의 커밋과 게시 태그, 아래 조회 결과, 웹 `/store/`와 추천 API 응답을 대조한다.

```sh
kubectl -n argocd get applications -o custom-columns=APP:.metadata.name,BRANCH:.spec.source.targetRevision,REV:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status
kubectl -n default get deploy frontend backend -o custom-columns=APP:.metadata.name,READY:.status.readyReplicas,IMAGES:.spec.template.spec.containers[*].image
kubectl -n default get configmap airflow-worker-release -o yaml
```

`Healthy`여도 `OutOfSync`이면 `argocd app diff <앱 이름>`으로 다른 리소스를 확인한다. 복구할 때는 이전에 검증한 digest 포함 이미지 주소를 다시 지정하고 Airflow는 해당 커밋도 함께 복원한다. 변경 범위를 확인한 뒤 해당 앱만 동기화하고 위 검사를 반복한다.

## 11-7 배포 설정 원본

### Jenkins 자격 증명 등록

GitHub에서 소유자 `seonghyeonjo2`의 `MLO01-FINAL-5TEAM-GitOps` 저장소만 선택해 용도별 fine-grained 토큰을 발급한다.
Jenkins의 Credentials에서 잡이 접근할 수 있는 저장소를 선택해 아래 ID와 유형으로 등록한다. 쓰기 토큰과 SSH 키는 신뢰하는 배포 잡만 사용할 수 있도록 접근 권한을 제한한다.

| Jenkins ID | 유형 | 사용처와 입력 |
| --- | --- | --- |
| `team5-gitops-main-read-https` | Secret text | CI와 설정 검토용. Secret에 GitOps 저장소의 Contents 읽기 토큰 입력 |
| `team5-gitops-main-write` | Secret text | 승인 후 이미지·설정 반영과 복구용. Secret에 Contents 읽기·쓰기 토큰 입력 |
| `argocd-deploy-ssh` | SSH Username with private key | 기존 배포 계정과 제한된 SSH 키 사용 |
| `argocd-deploy-known-hosts` | Secret file | 배포 서버의 검증된 known_hosts 파일 사용 |

개발 저장소 체크아웃은 Jenkins SCM을 사용한다. 전용 저장소는 신뢰한 dev에서만
`dispatcher/ci.py read-main` 또는 `read-review`로 읽는다. Git 자격 증명 도우미는 해당 명령에서만
`GITOPS_READ_TOKEN`을 사용한다. 저장소 주소와 인자에 토큰을 넣지 않고 리다이렉트도 허용하지 않는다.
토큰과 키는 Git 또는 빌드 파라미터에 저장하지 않는다. 자격 증명 등록만으로 게시와 배포가 켜지지 않는다.
Argo CD에는 전용 저장소를 읽을 수 있는 접근 권한을 별도로 설정한다.

### Jenkins와 Argo CD의 배포 방식 구분 (#379)

| 경로 | Application 배포 원본 | 동기화 및 복구 |
| --- | --- | --- |
| 기존 Jenkins 직접 동기화 | 엔코아 `dev`의 `infra/srcs/kubernetes/...` | `syncPolicy.automated` 항목 없이 Jenkins가 선택한 리비전만 동기화한다. 단일 이미지 변경과 직접 복구에도 같은 제한을 적용한다. |
| GitOps 전환 후 | [앱 등록 파일](argocd/gitops-main.yaml)의 전용 저장소 `main` 아래 `apps/...` | 승인된 Git 변경을 Argo CD가 자동 동기화한다. `prune`, `selfHeal`, `allowEmpty`는 꺼 두고 `FailOnSharedResource=true`를 유지한다. 복구도 Git 이력에 남긴다. |

직접 배포는 실행 가능한 앱 전체를 후보 적용 상태 진입과 잠금 전에 조회하고, 잠금 안에서 다시 검사한다.
일반 GitOps CI는 변경 대상과 빌드 입력으로 사용하는 앱의 배포 설정을 검사한다. 등록되지 않은 다른 앱은 빌드를 막지 않는다.
공유 이미지의 전체 게시 기록은 유지한다. CD는 배포 대상의 등록과 원본을 확인하고, 미등록·수동 전용 앱은 `hold-cutover`로 남긴다.
Airflow와 제어 태스크, Spark와 Delta가 함께 변경될 때는 각각의 묶음을 유지한다. 배포할 앱이 없으면 승인 요청 전에 보류한다.
이미지와 설정 변경 모두
대상 앱의 원본·동기화 정책과 기준 커밋을 먼저 확인한다. 다른 방식으로 자동 전환하지 않는다.
오프라인 단위 검사 프로세스만 Jenkins의 `CD_*`와 `REDEPLOY_SERVICE`를 상속하지 않는다.

전환 전에는 직접 배포를 중지한 상태에서 기존 앱의 자동 동기화와 삭제 설정을 별도 확인한다.
특히 `dev`에서 자동 동기화가 켜져 있으면 Jenkins가 중단되어도 Argo CD는 변경을 적용할 수 있다.
기존 이미지 재정의·패치와 렌더링 차이를 검토하고 필요한 값을 전용 저장소에 보존한 뒤 앱별로 전환한다.
이 코드의 병합만으로 실행 중인 Application의 원본이나 정책은 바뀌지 않는다.

GitOps 전환 대상은 argocd/gitops-main.yaml과 전용 저장소의 migration/ownership/sources.yaml이 함께 지정한다.
배포 YAML과 관리 ConfigMap은 전용 저장소 main의 apps 아래에서 수정한다. 엔코아에는 Jenkins, Application 등록,
빌드·시험 입력과 전환 이전 실행기 호환용 파일을 유지한다. 외부 ConfigMap의 내용과 Secret은 복제하지 않는다.

- CI와 CD 잡에 CD_GITOPS_ENABLED=true를 함께 설정할 때만 사용한다. 기존 설정은 자동으로 바뀌지 않는다.
- 신뢰한 dev CI는 읽기 전용 HTTPS 자격 team5-gitops-main-read-https로 main을 별도 체크아웃한다.
  GitOps는 폴링과 소스 아카이브에서 제외한다. CD 쓰기 자격을 CI에 주지 않는다.
- 계획의 gitops_revision은 호환성 시험에 사용한 커밋이다. API 또는 ML 단독 변경은 이 커밋의 상대 이미지로 검사한다.
- 관리 대상의 기존 dev 설정 변경은 검사만 하고 gitops_validation_only에 기록한다.
  코드와 함께 들어온 경우의 판정 기준은 아래 11-8을 따른다.
- 등록 전 전용 저장소에서 `python -B validation/ownership/verify.py <엔코아_저장소_경로>`를 기본 모드로 실행한다. 최초 airflow-task 이미지가 필요하다.
  전용 저장소 설정 단독 변경은 별도 검토·동기화가 필요하며 이 CI가 자동 배포하지 않는다.

### Argo CD 전용 저장소 연결과 앱별 전환 (#379-10)

[전환 도구](argocd/gitops_cutover.py)는 로컬 입력만 읽는다. 출력은 검토용이며 클러스터에 적용되지 않는다.
[최종 등록 파일](argocd/gitops-main.yaml)을 통째로 적용하면 기존 앱 15개의 자동 동기화가 동시에 켜질 수 있다.
`live-redis-consumer`는 GitOps `main`의 `apps/live-redis-consumer`를 참조하며 최초 수동 등록안 생성만 허용한다.
기존 앱 변경, 자동 동기화 활성화와 이미지 배포는 이 앱의 등록 단계에서 차단한다.
전환 중에는 Jenkins 직접 배포·설정 반영과 GitOps main 변경을 중지한 상태에서 앱 하나씩 검토한다.
실제 변경에는 운영 승인이 필요하다.

1. **저장소 등록 준비**. Jenkins 토큰 등록과 Argo CD 저장소 연결은 별개다.
   `python -B infra/srcs/kubernetes/ci-cd/argocd/gitops_cutover.py repository`는 토큰이 없는
   Kustomization만 출력한다. 등록 시에는 두 저장소와 Jenkins 작업 공간 밖의 비공개 임시 디렉터리에
   이 출력을 `kustomization.yaml`로 두고 GitOps 저장소 하나에 Contents 읽기 권한만 있는 토큰을
   줄바꿈 없이 `read-token`으로 공급한다. 이 구성은 argocd 네임스페이스에 default 프로젝트 전용
   `team5-gitops-read` Secret 하나를 만든다. 쓰기 토큰은 사용하지 않는다. 기존 URL 등록과 이름 충돌을
   먼저 확인하고, 실제 등록은 승인 후에만 수행한다. 렌더링된 Secret은 로그나 파일, Git에 남기지 않는다.
   [Argo CD 저장소 등록 형식](https://argo-cd.readthedocs.io/en/stable/operator-manual/declarative-setup/)
2. **비교 입력**. 저장소 연결 후 아래 예시처럼 새로 고침을 강제하지 않고 상태만 확인한다.
   전체 앱 목록에는 재정의 값이 있을 수 있어 파이프로만 전달한다. 예시는 Bash와 jq 기준이다.

   ```bash
   tool=infra/srcs/kubernetes/ci-cd/argocd/gitops_cutover.py
   url=https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps.git
   repo_status() {
     argocd repo get "$url" --project default -o json |
       jq '{repo,type,project,insecure,connectionState:{status:.connectionState.status}}'
   }
   apps() { kubectl -n argocd get applications.argoproj.io -o json; }
   apps | python -B "$tool" audit
   apps | python -B "$tool" stage --app cloudflared --repo <(repo_status)
   ```

3. **수동 비교**. `stage`는 연결 상태가 Successful일 때만 자동 동기화를 끈 단일 앱 정의 또는
   기존 앱의 UID·resourceVersion을 검사하는 JSON 패치를 출력한다. 신규 앱은 생성 전용으로 다룬다.
   기존 자동 동기화·삭제, 이미지 재정의, 패치, 무시 규칙, 진행 중인 작업과 상태 불일치가 있으면
   먼저 운영값을 GitOps에 보존하고 차이를 해결한다. 기존 Spark 소유권도 확인한다.
   `missing`은 등록이 없다는 뜻이며 해당 워크로드가 없다는 뜻은 아니다.
   실제 전환 전 이미지, ConfigMap, 실행 중인 배치·워크로드, 체크포인트와 변경 전 앱 복구 경로를 검토한다.
   같은 digest라도 태그에 digest를 추가하면 Pod 템플릿이 바뀌어 재시작할 수 있다.
4. **자동 동기화 검토**. 수동 비교 단계가 적용된 뒤 동일 GitOps main의 전체 SHA와 비교 원본,
   Synced 및 Healthy를 확인한다. 차이가 있으면 자동으로 동기화하지 않고 별도 변경 절차를 따른다.
   `apps | python -B "$tool" enable --app cloudflared --repo <(repo_status) --revision "$reviewed_sha" --live <(live_inputs cloudflared) --rendered <(rendered cloudflared)`는
   해당 앱의 자동 동기화만 켜는 패치를 출력한다. 아래 설정 대조 절의 두 입력 함수를 먼저 준비한다. 기존 UID와 resourceVersion이 바뀌면 다시 검토한다.
   적용 직전에 main SHA와 활동 상태를 다시 확인한다. 이 도구는 main을 잠그거나 작업 안전 검사를 대신하지 않는다.
   적용 후 해당 앱의 실제 상태와 서비스 응답을 확인한 뒤 다음 앱으로 넘어간다.

### GitOps 앱 14개 전환 전 설정 대조 (#379-14-4, #338)

`compare`는 Deployment와 해당 ConfigMap만 입력받는다. Secret 값과 전체 네임스페이스 덤프는 사용하지 않는다.
등록된 모든 앱의 `reconcile`과 `enable`은
이 비교를 다시 수행한다. 아래 함수는 앞 절의 `tool` 및 검토한 GitOps 커밋의 깨끗한 작업 폴더 `gitops`를 사용한다.
`reviewed_sha`는 현재 원격 main과 대조한다. 비교 중 main이 바뀌면 다시 시작한다.

```bash
live_inputs() {
  local app=$1 dep refs ref
  local -a targets=("$app")
  case "$app" in
    redis-consumer) targets=(redis-consumer redis-recovery-watcher) ;;
    spark-nov-full) targets=(spark-decision) ;;
    delta) targets=(delta-loader) ;;
    airflow-task-release)
      kubectl -n default get configmap "$app" -o json | jq -s '{kind:"List",items:.}'
      return ;;
    replay|day-close)
      local -a maps=(redis-consumer-run nov-full-20261212-run airflow-training)
      [ "$app" != replay ] || maps+=(pipeline-config)
      {
        kubectl -n default get configmap "$app-template" -o json |
          jq '{kind,metadata:(.metadata|{name,namespace,deletionTimestamp}),data}'
        kubectl -n default get configmap "${maps[@]}" -o json |
          jq '.items[] | {kind,metadata:(.metadata|{name,namespace,deletionTimestamp}),
            data:(.data|with_entries(select(.key as $k |
              ["RUN_ID","ACTION_TOPIC","REFINED_TOPIC","DATA06_REPLAY_SPEED","REPLAY_RUN_ID","KAFKA_BOOTSTRAP_SERVERS"] | index($k))))}'
        if [ "$app" = replay ]; then
          kubectl -n default get deployment redis-consumer -o json |
            jq '{kind,metadata:(.metadata|{name,namespace,deletionTimestamp}),
              spec:{template:{spec:{containers:[.spec.template.spec.containers[] | select(.name=="redis-consumer") |
              {name,env:[.env[]|select(.name as $k |
                ["RUN_ID","ACTION_TOPIC","REFINED_TOPIC","DATA06_REPLAY_SPEED","KAFKA_BOOTSTRAP_SERVERS"] | index($k))]}]}}}}'
        fi
      } | jq -s '{kind:"List",items:.}'
      return ;;
  esac
  if [ "$app" = redis-consumer ]; then
    jq -es 'if length != 4 or (.[0:3] | any(.metadata.continue // "" | length > 0))
            then error("Incomplete Redis inventory")
            else {kind:"List",items:[.[0].items[],.[1].items[],.[2].items[],.[3]]} end' \
      <(kubectl -n default get deployment "${targets[@]}" -o json) \
      <(kubectl -n default get rs,pod -l 'app in (redis-consumer,redis-recovery-watcher)' -o json) \
      <(kubectl -n default get hpa -o json) \
      <(kubectl -n default get pvc delta-state -o json)
    return
  fi
  dep=$(kubectl -n default get deployment "${targets[@]}" -o json) || return 1
  case "$app" in
    mlflow)
      jq -es 'if length != 5 or (.[2:] | any(.metadata.continue // "" | length > 0))
              then error("Incomplete MLflow inventory")
              else {kind:"List",items:[.[0],.[1],.[2].items[],.[3].items[],
                    (.[4].items[] | select(.spec.scaleTargetRef.name=="mlflow"))]} end' \
        <(printf '%s' "$dep") \
        <(kubectl -n default get service mlflow -o json) \
        <(kubectl -n default get rs,pod -l app=mlflow -o json) \
        <(kubectl -n default get endpointslice -l kubernetes.io/service-name=mlflow -o json) \
        <(kubectl -n default get hpa -o json)
      return ;;
    cart-worker|conversion-request-worker|spark-nov-full|delta)
      jq -s '{kind:"List",items:.}' <<<"$dep"
      return ;;
  esac
  refs=$(jq -r '.spec.template.spec | (.containers + (.initContainers // []))[] |
    (.envFrom[]?.configMapRef.name, .env[]?.valueFrom.configMapKeyRef.name) | select(.)' <<<"$dep") || return 1
  {
    printf '%s\n' "$dep"
    if [ "$app" = airflow ]; then
      refs="$refs airflow-config airflow-control-config airflow-training airflow-executor airflow-worker-release"
      refs="$refs airflow-dag airflow-managed-dags airflow-task-release"
    fi
    for ref in $(printf '%s\n' $refs | sort -u); do
      kubectl -n default get configmap "$ref" --ignore-not-found -o json
    done
  } | jq -s '{kind:"List",items:.}'
}
rendered() {
  local path=$1
  [ "$path" != feedback-bronze-1216 ] || path=feedback
  [ "$path" != spark-nov-full ] || path=spark
  [ "$(git -C "$gitops" rev-parse HEAD)" = "$reviewed_sha" ] &&
    [ -z "$(git -C "$gitops" status --porcelain)" ] &&
    kubectl kustomize "$gitops/apps/$path"
}
app=frontend
python -B "$tool" compare --app "$app" --live <(live_inputs "$app") --rendered <(rendered "$app") \
  --runtime-hashes "$runtime_hashes"
```

### 실행 코드 ConfigMap과 개발 소스 대조 (#338, 11-74)

`frontend`, `redis-consumer`, `delta`는 `compare`, `reconcile`, `enable`에
해당 앱의 `--runtime-hashes`가 필요하다. 전환 시점에 별도 확인한 공개 ConfigMap JSON을
표준 입력으로 전달한다. Redis는 컨슈머와 복구 워커의 ConfigMap 두 개를 한 List에 넣는다.
아래 도구는 클러스터를 조회하지 않는다. 비밀정보와 다른 리소스를 입력하지 않는다.

```bash
runtime_hashes="$private_dir/$app-hashes.json"
python -B "$(dirname "$tool")/runtime_code.py" < "$public_configmaps" > "$runtime_hashes"
```

| 대상 | 마운트 파일 | 비교 기준 |
|---|---|---|
| frontend / django | replay_clock.py | web/store/replay_clock.py |
| redis-consumer | 기존 redis_kafka.py | 검토된 기존 조합의 CD_REDIS_LEGACY_SHA256 및 고정 해시 |
| delta-loader / driver | refined.py, delta_memory.py, feature_history.py | data-pipeline/data06의 같은 이름 파일 |
| redis-recovery-watcher | verify-saved-restart.py | [#211 분할 검증 진입점](argocd/runtime-sources/redis-saved-restart-211-3c0737ca8f39/verify-saved-restart.py.txt) |
| redis-recovery-watcher | partitioned_restart.py | [#211 분할 검증 모듈](argocd/runtime-sources/redis-saved-restart-211-3c0737ca8f39/partitioned_restart.py.txt) |

- 입력은 실제 ConfigMap의 파일 키별 SHA-256으로 변환한다. 줄바꿈만 CRLF에서 LF로 정규화한다.
  전환 검사는 검토한 개발 체크아웃에서 수행한다. 명시한 파일 집합과 경로가 변경되면 보류한다.
  런타임에서 얻은 해시를 신뢰 기준으로 복사하지 않는다.
- CI는 마운트 경로, 파일 키, 읽기 전용 여부와 소유권을 확인한다. CD는 GitOps 반영·복구 전후에
  대상 Deployment와 ConfigMap을 재조회한다. Redis·Delta의 기존 실행 프로세스 검사도 유지한다.
  ConfigMap 대조만으로 실행 중인 파드의 파일이나 이미지 내장 코드의 일치까지 입증할 수 없다.

#### Redis 복구 감시기 원본 확인 (#338, 11-77)

- `redis-saved-restart-211-3c0737ca8f39`의 기준은 #211의 2026-12-20 로컬 Git 스냅숏
  `fc0af2a1a550af0cddf4d91bb0dafea806abf4da`에서 가져온 두 파일이다.
  기존 `infra/srcs/kubernetes/redis-consumer/verify-saved-restart.py`는 분할 검증 모듈을 사용하지 않는다.
  배포용 스크립트는 그대로 두고 위 표의 텍스트 사본만 대조에 사용한다. CI/CD에서 이 사본을 실행하거나 배포하지 않는다.
- CI는 두 사본의 LF 기준 SHA-256을 [WATCHER_DIGESTS](argocd/runtime_code.py)와 비교한다.
  변경할 때는 개발 원본에서 진입점과 모듈을 함께 확보하고, 출처와 변경 내용을 검토한 뒤 사본과 해시를 함께 갱신한다.
  두 사본의 변경만으로는 이미지나 배포 후보를 만들지 않는다.
- 전환 검사와 CD는 감시기 두 파일을 항상 확인하고 기존 이미지에서만 컨슈머 ConfigMap도 검사한다. 파일 누락, 잘못된 마운트,
  해시 차이가 있으면 차단한다. 감시기 두 파일이 일치해도 컨슈머가 다르면 그룹 ID와 소비 위치를 검토하기 전에는
  전환하지 않는다. 운영 ConfigMap을 기준으로 해시를 자동 등록하거나 실행 중인 그룹·체크포인트를 변경하지 않는다.

### Redis 컨슈머 이미지 전환 비교 (#338, 11-77-1)

기존 `38d0e69` 이미지와 `nov-full-redis-writes-e8a80e59a2` 마운트는 함께 확인한다.
기존 이미지의 `replay_policy.py`에는 새 `redis_kafka.py`가 사용하는 `redis_group_id`가 없다.
ConfigMap만 새 코드로 교체하면 이 의존성이 누락된다. 반대로 이미지 태그만 변경하면 기존 마운트가 새 코드를 덮는다.

1. [이미지 검사](dispatcher/smoke.sh)는 두 모듈과 stream.py, redis_recovery_ready.py를 체크아웃과 대조하고 일반·복구 그룹명을 검사한다.
2. 기존 및 제안 GitOps 설정에서 각각 `apps/redis-consumer`를 렌더링한다. 제안은 컨슈머의 이미지와 코드 마운트·볼륨만 변경한다.
   다음 비교는 두 렌더링 결과 중 `redis-consumer` Deployment만 검사한다. 해시는 기존 마운트의 LF 기준 관측값이며
   이미지 주소는 CI에서 검증한 태그와 digest를 사용한다.

```sh
python -B infra/srcs/kubernetes/ci-cd/argocd/redis_transition.py old.yaml proposed.yaml \
  --image "$ci_data06_image" --mounted-sha256 "$mounted_redis_kafka_sha256"
```

3. 비교 성공은 배포 승인이 아니다. 기존 관측값을 CD의 신뢰 기준으로 사용하지 않는다.
   기존 파일을 별도로 검토한 뒤에만 CD 환경에 `CD_REDIS_LEGACY_SHA256`을 지정한다. 미설정 또는 고정 해시와 불일치하면 중지한다.
   감시기 ConfigMap은 유지한다. 기존 그룹명 `<RUN_ID>-redis-group`, 토픽과 파티션을 유지하고,
   명시적 환경변수와 상속 설정 모두에 `DATA06_REDIS_GROUP_ID`가 없어야 한다.
   배포 전후 소비자 3개와 파티션별 커밋 위치를 대조한다. 입력 변경·오프셋 후퇴·복구 중에는 진행하지 않는다.

GitOps CD는 Kafka가 보고한 각 멤버의 접속 IP를 Ready 컨슈머의 `status.podIP` 또는 `status.hostIP`와 대조한다.
세 파드와 세 주소가 일대일로 대응해야 한다. 같은 노드에 여러 컨슈머가 있다면 각각의 파드 IP로 구분할 수 있어야 한다.
한 파드에 두 주소가 대응하거나, 노드 주소만으로 두 파드를 구분할 수 없거나, 외부 주소가 섞이면 중지한다.
이 검사는 주소 대응을 확인한다. 최초 인수 증빙의 `owners`는 계속 파드 UID별로 기록한다.

#### 최초 이미지 전환과 복구 (#338, 11-77-2)

- 엔코아 검사 코드부터 적용한다. 기존 GitOps의 직접 마운트는 검사할 수 있지만 이 상태에서는 이미지 교체를 거부한다.
  GitOps에서 기존 마운트를 검토된 한시적 Kustomize 패치로 옮긴 뒤 렌더링 결과가 기존과 같아야 한다.
- 승인·잠금·복구 조건을 통과한 새 data06 digest로 컨슈머와 감시기 이미지를 함께 갱신한다.
  최초 변경에서만 패치를 함께 제거한다. 이후에는 컨슈머 코드 ConfigMap을 요구하지 않는다.
  `redis_transition.PATCH_SLOTS`는 kustomization.yaml 전체를 LF로 정규화한 해시별로 코드 마운트와 볼륨의 삽입 위치를 고정한다.
  엔코아에서 기존 순서(인덱스 1)와 운영 순서(인덱스 2)를 모두 지원한 뒤 GitOps 순서를 변경한다. 두 위치가 섞인 패치는 거부한다.
- 교체 후 세 파드의 이미지와 `redis_kafka.py` 및 `replay_policy.py`를 CI 체크아웃과 비교한다.
  실패하면 기존 Git 트리를 복원한다. 복구 전 기존 외부 코드 내용, 복구 전후 그룹과 파티션별 위치를 확인한다.
  진행 위치가 달라졌거나 원본이 없으면 자동 복구를 중지한다. 기존 ConfigMap은 삭제하거나 덮어쓰지 않는다.

#### 중지된 Job의 배포 대기 기준 (#338, 11-106)

재생·일 마감은 `pipeline`, Redis 복구는 `redis` 잠금으로 보호한다. 실행 인자에 `replay`가 있는 작업도 기존처럼 검사한다. 중지 기간이나 과거 실행 ID만으로 제외하지 않는다.

| 관측된 상태 | 배포 판단 |
|---|---|
| 완료·실패한 Job 또는 해당 잠금 범위 밖인 Job | 기존처럼 대기 대상에서 제외 |
| 중지 요청만 있거나 활성·준비·종료 중인 파드가 있음 | 변경 전에는 대기 후 재검사, 교체 후에는 검증 실패 |
| 중지가 확인되고 연결된 작업 파드가 모두 종료됐으며 재개 차단 정책이 확인됨 | 이 Job으로 인한 대기만 해제 |
| 생성만 제한하는 기존 정책, 감사 전용 바인딩, 정책 갱신 중 | 계속 대기 |
| 조회 실패 또는 불완전한 목록 | 배포 중단 후 조회 권한과 증빙을 점검 |

- `spec.suspend=true`와 컨트롤러의 `Suspended=True`가 모두 필요하다. Job UID와 이름을 파드의 소유자 참조 및 Job 라벨과 대조한다. 종료 중이거나 상태를 알 수 없는 관련 파드가 있으면 진행하지 않는다.
- [배포 잠금 정책](argocd/release-lock.yaml)에서 두 Job 정책은 생성과 중지 해제, 보호 대상을 바꾸는 이름 접두사와 앱 라벨 변경을 제한한다. 해당 슬롯이 비면 정상 재개할 수 있다. Airflow 파드 생성 정책과 실행 중인 작업의 중지·상태 보고는 유지한다.
- Jenkins는 해당 정책·바인딩을 이름으로 조회하고 승인된 정의, 정책 세대 및 형식 검사 결과와 대조한다. 일시 중지 예외에는 해당 객체의 조회와 기본 네임스페이스 파드 목록 읽기가 필요하다. Job 변경 권한은 필요하지 않다. 잠금 전, 잠금 획득 후, 스트리밍 교체 전후마다 다시 판단한다. 기존 잠금 소유자와 생성 거부 검사도 유지한다.
- 실제 전환 때는 두 Job 정책과 바인딩을 별도로 검토한다. 사용 중인 `team5-release-lock` ConfigMap을 초기값으로 덮어쓰지 않는다. 코드 병합만으로 클러스터 정책이 바뀌지 않는다. 제어 파일 변경에 따른 `CD_ARGOCD_REVIEWED_SHA256` 검토도 필요하다. Job의 재개나 삭제는 배포기가 수행하지 않는다.

#### Jenkins 배포 SSH의 잠금 조회 (#338, 11-108)

일반 배포 키에는 서버에서 관리하는 `/opt/team5/gitops-ssh/dispatch.py`가 연결된다. 저장소의 [잠금 조회 코드](argocd/lock_reads.py)는 이 제한기의 `reads(q)`에만 연결한다. 기존 SSH 명령 해석, 네임스페이스 제한, 필터가 있는 파드 조회, 잠금 갱신, 쓰기 및 복구 검사는 그대로 유지한다. 별도 계정의 [웹 ConfigMap 복구](argocd/recovery_ssh.py)에는 적용하지 않는다.

모든 요청은 [기존 배포 클라이언트](argocd/rollout.py)가 보내는 `kubectl -n default get … -o json` 형식을 사용한다. 아래 마지막 세 요청은 클러스터 범위 객체의 이름별 조회다. 정책 전체 목록이나 다른 이름, 단일 객체만 지정한 요청, 순서 변경, 추가 옵션은 허용하지 않는다.

| 조회 조합 | 반환하는 정보 |
|---|---|
| `jobs` | 목록 종류와 리소스 버전, Job의 신원과 분류, 중지 요청, 상태 조건의 종류·값, active·ready·terminating 수. 실행 인자는 재생 여부로만 표시한다. |
| `pods` | 목록 종류와 리소스 버전, 파드 신원과 소유자, Job 연결 라벨, 기존 앱·Operator 라벨, 종료 시각과 단계 |
| `team5-release-lock` 정책과 바인딩 | 재생·일 마감 잠금 정의와 정책 세대, 형식 검사 결과 |
| `team5-release-lock-redis` 정책과 바인딩 | Redis 복구 잠금의 같은 정보 |
| 위 두 쌍을 순서대로 조회 | 두 잠금에 모두 해당하는 Job의 재개 차단 증빙 |

각 쌍은 `validatingadmissionpolicy/<이름>`, `validatingadmissionpolicybinding/<이름>` 순서다. 정책과 바인딩은 [배포 전 검사](argocd/job_guard.py)가 제한 조건 변경을 감지할 수 있도록 전체 `spec`을 비교한다. 주석, 환경변수, 원래 명령행, 컨트롤러 메시지와 정책 경고 원문은 반환하지 않는다. 불완전한 목록, 조회 실패, 정책 누락·중복은 배포를 허용하지 않는다. 생성만 막는 정책에서는 관련 중지 Job이 계속 대기한다.

**로컬 검토 사본 준비**

서버 제한기 원본은 이 저장소에 포함하지 않는다. 검토자가 별도로 확보한 신뢰할 수 있는 사본과 새 출력 경로를 모두 저장소 밖에 둔다. 저장소 루트에서 다음 명령으로 로컬 검토용 파일만 만든다.

```bash
python3 -B infra/srcs/kubernetes/ci-cd/argocd/prepare_lock_reads.py \
  "$REVIEW_DIR/dispatch.py" "$REVIEW_DIR/dispatch.review.py"
```

[사본 생성기](argocd/prepare_lock_reads.py)는 11-107에서 확인한 원본의 LF 기준 SHA-256 앞 12자리와 기존 조회 분기를 점검한다. 이 값은 버전 차이를 찾는 용도다. 원본 출처와 전체 변경 내역은 따로 검토한다. 원본이 다르면 해당 버전을 다시 확인한다. 출력 파일이 있으면 덮어쓰지 않는다. 원본이나 사본을 Git, Jenkins 산출물, 로그에 포함하지 않는다.

병합이나 사본 생성으로 운영 제한기가 바뀌지 않는다. 실제 반영은 별도 승인 후 기존 제한기를 보존한 상태에서 진행한다. 두 Job 정책과 바인딩, 제어 파일 검토 해시, 배포 키로 반환되는 필드를 확인한다. 복구 시 기존 제한기를 복원하고 재개 보호가 증명되지 않는 Job은 계속 대기시킨다. 이 과정에서 잠금 ConfigMap을 초기화하거나 Job을 재개하지 않는다.

#### Redis 최초 인수와 실행 파일 보존 (#338, 11-103)

첫 동기화 범위는 기존 두 Deployment의 인수다. `38d0e69`와 코드 마운트, 컨슈머 3개와 감시기 1개, 초기화 이미지, `delta-state` PVC를 유지한다. 컨슈머 코드를 이미지로 옮기는 승격은 이 단계와 분리한다. 운영에서 수집하는 원본은 보호된 환경에서만 다루고 명령 출력, 파드 정보, 실행 ID, 잠금 소유자와 오프셋을 Git 또는 채팅에 올리지 않는다.

**1. 검토용 기준 수집**

검토한 main의 전체 SHA와 위의 Bash 함수를 사용한다. 입력 파일은 읽기 권한을 제한한 임시 경로를 사용한다. 다음 예시는 조회와 로컬 비교만 수행한다. `redis_handover.py`는 공개 ConfigMap 네 개를 받아 키 값 원문 대신 UID와 해시를 출력한다. 실행 환경에서는 `envFrom`보다 명시적 설정의 우선순위가 높으므로 실행 ID를 두 ConfigMap 사이에 복사하지 않는다.

```bash
redis_inputs() {
  kubectl -n default get configmap redis-consumer-run nov-full-20261212-run \
    nov-full-redis-writes-e8a80e59a2 redis-saved-restart-211-3c0737ca8f39 -o json |
    python -B "$(dirname "$tool")/redis_handover.py"
}
redis_review() {
  python -B "$tool" "$1" --app redis-consumer --revision "$reviewed_sha" \
    --live <(live_inputs redis-consumer) --rendered <(rendered redis-consumer) \
    --redis-inputs <(redis_inputs) "${@:2}"
}
redis_review redis-baseline
```

기존 `compare`도 두 Deployment와 외부 파일 해시를 확인한다. `redis-baseline`은 두 불변 코드 ConfigMap, 실행 설정, 컨테이너·초기화 이미지 digest, Ready 상태와 소유 Deployment·ReplicaSet, 복구 감시기의 읽기 전용 볼륨 및 PVC를 함께 확인한다. `mode=review-only`는 승인·배포 성공 기록이 아니다. 대상 SHA나 파드가 바뀌면 기준을 다시 수집한다.

**2. 최초 동기화 전후 증빙**

동일 작업이 잠금을 확보한 상태에서 별도 수집한 `$proof` JSON을 검토한다. 전환 전 `before`, 전환 후 `after` 객체에 각각 다음 필드를 기록한다. 실제 관측 결과가 없으면 진행하지 않는다. `redis-preflight`는 Job 목록, 잠금 소유권 및 전달받은 증빙을 대조한다. 이 명령은 잠금이나 승인 획득, Kafka 조회와 배포를 직접 실행하지 않는다.

| 필드 | 확인 방법 |
|---|---|
| `snapshot`, `application_uid`, `owner` | 그 시점의 `redis-baseline` 원문, Argo CD 앱 UID, pipeline·redis·airflow 잠금의 동일 작업 소유자 |
| `files` | 파드 UID별 파일명과 LF 정규화 SHA-256. 각 컨슈머는 stream.py, redis_kafka.py, replay_policy.py, 감시기는 verify-saved-restart.py, partitioned_restart.py, redis_recovery_ready.py를 확인한다. `stream_probe.py`의 files 모드는 파일을 읽기만 한다. 기대 해시를 관측값으로 복사하지 않는다. |
| `group`, `topic`, `group_stable` | 실제 Kafka 그룹과 토픽 이름의 UTF-8 SHA-256, STABLE 확인. 기존 실행 ID와 `-redis-group`을 결합한 그룹 및 명시한 REFINED_TOPIC과 대조한다. |
| `partition_count`, `owners`, `positions` | 브로커의 전체 파티션 수, 컨슈머 파드 UID별 파티션 번호 문자열 배열, 파티션 번호 문자열별 정수 커밋 위치. 진행 중인 재할당·누락·중복 및 최초 인수 중 담당 파드나 커밋 위치 변경을 허용하지 않는다. |
| `admission_verified`, `caught_up`, `replay_idle`, `recovery_idle`, `tasks_idle`, `training_idle` | 실행 차단 정책, 지연 해소, 재생·복구 Job과 Airflow·학습 유휴를 확인한 불리언. 중지된 관련 Job은 아래 재개 차단 증빙을 함께 확인한다. |
| `image_available`, `state_verified` | 기존 digest 재기동 가능성과 Redis 상태·복구 원본 보존을 확인한 불리언 |

기존 관리 절차에서 독립적으로 검토한 `CD_REDIS_LEGACY_SHA256`과 `CD_STREAM_RUN_ID`가 필요하다. 확인되지 않은 실제 값은 등록하지 않는다. 증빙 파일은 위 필드를 직접 검토한 결과다. 작업 종료, 재시작, 잠금 변경 또는 근거 만료 시 다시 수집한다.

관련 Job이 중지된 경우에만 `--redis-resume-guard`에 두 목록을 전달한다. 목록은 별도 파일로 저장하지 않는다. 보호 대상이 없을 때는 이 인자를 생략할 수 있다. 재개 차단 증빙은 실행 ID, 기존 잠금 및 소비 위치 검사를 대체하지 않는다.

```bash
# 관련 Job이 중지 상태인 경우에만 아래 읽기 전용 증빙을 같은 잠금 구간에서 수집한다.
redis_resume_guard() {
  jq -es 'if length != 2 then error("Incomplete resume evidence") else
    {policies: .[0], pods: (.[1] | .items |= map({kind, metadata: (.metadata |
      {namespace, ownerReferences, labels, deletionTimestamp}), status: {phase: .status.phase}}))} end' \
    <(kubectl get validatingadmissionpolicy/team5-release-lock \
        validatingadmissionpolicybinding/team5-release-lock \
        validatingadmissionpolicy/team5-release-lock-redis \
        validatingadmissionpolicybinding/team5-release-lock-redis -o json) \
    <(kubectl -n default get pods -o json)
}
redis_guard() {
  apps | redis_review "$1" --redis-jobs <(kubectl -n default get jobs -o json) \
    --redis-lock <(kubectl -n default get configmap team5-release-lock -o json) \
    --redis-evidence "$proof" "${@:2}"
}
redis_guard redis-preflight --redis-resume-guard <(redis_resume_guard)
# 별도 승인한 최초 수동 동기화 이후, after 증빙까지 확보했을 때만 패치를 검토한다.
redis_guard enable --repo <(repo_status) --redis-resume-guard <(redis_resume_guard)
```

`enable`은 동일한 두 시점의 기록과 검토한 main의 성공 이력, Synced / Healthy, 자동 동기화 OFF를 확인하고 검토용 패치만 출력한다. 최초 인수 중 실패하면 기존 실행본과 외부 ConfigMap을 보존하고 수동 검토한다. Kafka 오프셋 초기화, 그룹 변경과 Redis 데이터 복원은 수행하지 않는다.

**3. 이후 새 이미지 승격**

`CD_STREAM_ENABLED`와 실제 적용, Discord 승인, 기존 잠금과 `CD_RECOVERY_PAIRS` 조건은 그대로 적용한다. 이전 GitOps 기준으로 만든 후보는 현재 main에서 재검증한다. data06의 공용 대상 replay도 함께 검토한다. 컨슈머의 기존 코드 마운트만 제거하고 감시기 파일과 PVC는 유지한다. Jenkins는 CI에서 이미지 내 네 파일을 대조하고 GitOps 교체 전후와 복구 후에는 실행 중인 두 역할의 파일을 확인한다. 기존 이미지의 진입 파일과 정책은 `38d0e69` 소스 기준이고 redis_kafka.py는 운영 승인 해시가 필요하다. 호환성이 입증되지 않거나 그룹·소비 위치가 달라지면 기존 자동 복구 차단 정책을 유지한다.

### 재생기·일 배치 전환 입력 확인 (#338, 11-73)

`replay`와 `day-close`는 `compare`, `reconcile`, `enable`에 모두
`--run-id "$approved_run_id" --job-evidence "$evidence_json"`을 추가한다. 위 함수로 읽은
자료를 별도 보관할 때는 승인된 공개 필드만 사용한다. 전환 비교에서는 다음처럼 로컬 파일만 읽을 수 있다.

```bash
python -B "$tool" compare --app "$app" --live "$public_list" --rendered "$rendered_template" \
  --run-id "$approved_run_id" --job-evidence "$evidence_json"
```

- 실행 ID는 별도 승인한 값으로 지정한다. 과거 실행 기록에서 임의로 고르지 않는다.
  두 재생 ConfigMap의 RUN_ID와 airflow-training.REPLAY_RUN_ID, 증빙의 replay_run_id를 대조한다.
  base, current, 끝이 하이픈인 값은 거부한다. 허용 문자는 소문자 영문과 숫자, 중간 하이픈이며 최대 63자다.
- 로컬 증빙은 GitOps docs/job-templates.md의 외부 리소스 목록과 같은 JSON 객체다.
  공통으로 replay_run_id, delta_state_phase, secret_keys의 team5-dockerhub 키 목록이 필요하다.
  재생기는 workload_path와 컨슈머의 Kafka 주소·설정 참조를 확인한다.
  일 배치는 release_template, online_redis_secret, configmaps와 secret_keys의 필수 키 목록을 대조한다.
  실행 ID는 Job 생성 시 주입한다. 기존 ID를 템플릿에 고정하지 않는다.
- Secret 원문과 전체 리소스 덤프는 증빙에 넣지 않는다. 로컬 파일 검사는 실제 파일 존재,
  권한, 실행기 동작을 보장하지 않는다. 전환 시 누락된 템플릿은 별도 최초 등록 승인이 필요하다.
  Jenkins CD는 기존 CD_JOB_EVIDENCE와 별개로 대상 환경에서 PVC 상태와 필수 키 이름을 직접 확인한다.

### 장바구니 워커와 MLflow 실행 이미지 대조

위의 `tool`, `rendered`를 사용한다. 기본 네임스페이스에서 앱 하나의 Deployment, ReplicaSet, Pod를 함께 읽는다.
입력은 파일로 남기지 않는다. 아래 조회는 빌드, 이미지 다운로드, 동기화 또는 파드 변경을 하지 않는다.

```bash
for app in cart-worker mlflow; do
  python -B "$tool" runtime-images --app "$app" \
    --live <(jq -s '{kind:"List",items:[.[0],.[1].items[]]}' \
      <(kubectl -n default get deployment "$app" -o json) \
      <(kubectl -n default get replicaset,pod -l "app=$app" -o json)) \
    --rendered <(rendered "$app") || echo "$app 확인 필요" >&2
done
```

`runtime_match`는 소유 관계와 Ready 상태를 확인한 파드의 imageID digest를 GitOps와 비교한 결과다.
`terminating`은 종료 중인 파드 수이며 실행 증빙에서 제외한다.
파드의 `status.phase=Failed`와 `status.reason=Evicted`가 모두 확인되면 과거 퇴거 기록으로 보고 실행·종료 수에 포함하지 않는다.
배포·복구 검사, 워커 교체, Redis 컨슈머 검사에서도 같은 기준을 사용한다. 퇴거 기록만 남았거나 대체 파드가 `Running` 및 `Ready=True` 조건을 충족하지 못하면 검사를 통과할 수 없다.
종료 중인 파드의 ConfigMap 참조는 계속 보호한다. `declaration_match`는 Deployment의 이미지 선언이 GitOps와 같은지 나타낸다.
실행 digest가 같아도 태그만 지정한 선언은 다음 기동의 동일성을 보장하지 않는다.
이 진단은 전환 승인이 아니다. 기존 compare와 enable의 이미지 고정 검사를 유지한다.

### MLflow 첫 동기화와 복구 기준 (#338, 11-102)

`mlflow-v1`을 같은 digest로 고정해도 Deployment 템플릿이 바뀐다. 단일 파드의 Recreate 교체 중에는 추적 요청이 실패할 수 있다. 첫 인수와 다른 CI 이미지 승격은 분리한다. 수동 동기화와 자동화 전환에는 각각 별도 승인이 필요하다.

앞서 정의한 Bash 함수와 검토한 GitOps main 전체 SHA를 사용한다. 입력은 기본 네임스페이스의 Deployment, Service, 소유 ReplicaSet과 Pod, 해당 Service의 EndpointSlice 및 이를 대상으로 하는 HPA다. 페이지 누락이나 읽기 오류가 있으면 중단한다. 원본 목록은 파이프로만 전달한다. 이 도구는 Git 원격, 클러스터, DB 또는 아티팩트 저장소를 직접 조회하거나 변경하지 않는다.

```bash
python -B "$tool" mlflow-baseline --app mlflow --revision "$reviewed_sha" \
  --live <(live_inputs mlflow) --rendered <(rendered mlflow)
apps | python -B "$tool" mlflow-preflight --app mlflow --revision "$reviewed_sha" \
  --live <(live_inputs mlflow) --rendered <(rendered mlflow) --mlflow-evidence "$proof"
```

- `mlflow-baseline`은 검토용 JSON만 출력한다. 태그가 같고 파드의 실제 digest도 일치하는 경우에만 선언에 digest를 추가하는 차이를 허용한다. 일반 `compare`와 `enable`은 고정되지 않은 선언을 계속 차단한다. 출력에는 전체 원본이나 비밀값이 없다. 검토한 GitOps 커밋·렌더링 해시와 이미지, Deployment·Service·Pod·컨테이너 식별자를 함께 보관한다.
- `$proof`는 별도 보관하는 JSON이다. `before.snapshot`에 직전 검사 출력을 넣는다. `before`의 나머지 항목은 아래 표의 관측 근거로 채운다. 작업자 확인 내용을 검증하는 도구이므로 근거 없이 참으로 채우지 않는다. 코드가 잠금을 잡거나 검사 결과를 발급하지 않는다. main, UID, 작업 상태가 바뀌거나 잠금이 풀리면 다시 수집한다.

| 항목 | 확인 근거 |
|---|---|
| `locks_held`, `writes_paused` | 같은 작업이 mlflow·airflow 잠금을 보유하고 외부 실험 기록 유입도 중단됨 |
| `tracking_idle`, `tasks_idle`, `training_idle` | MLflow 전체 실험에서 RUNNING·SCHEDULED 없음, Airflow 태스크와 학습 유휴 |
| `store`, `secret_refs_verified`, `image_available` | /health 및 실험 조회, 필수 Secret 키 참조, 대상 노드에서 복구 digest를 사용할 수 있음 |
| `experiment_sha256`, `artifact_sha256` | 기존 실험의 고정 메타데이터와 해당 실험의 같은 아티팩트 바이트를 각각 읽은 SHA-256 소문자 64자리 |

- 해시 외 항목은 검증된 불리언만 허용한다. 전환 직전 Argo CD 저장소 연결과 해당 앱의 정상 상태, 같은 main SHA, 자동 동기화 OFF를 다시 확인한다. `mlflow-preflight` 통과 후 승인된 수동 동기화는 MLflow 하나만 대상으로 한다. 사전 검사 결과 자체로 동기화되지 않는다.
- 교체 뒤 같은 방법으로 `after`를 채운다. 새 `snapshot`의 이미지 선언 일치, 새 파드와 컨테이너, 이전과 같은 실험·아티팩트 해시, Service의 Ready 엔드포인트, 해당 커밋에 대한 Synced / Healthy와 성공 이력이 필요하다. 아래 명령은 검토용 패치만 출력한다.

```bash
apps | python -B "$tool" enable --app mlflow --revision "$reviewed_sha" --repo <(repo_status) \
  --live <(live_inputs mlflow) --rendered <(rendered mlflow) --mlflow-evidence "$proof"
```

첫 동기화 실패 시 자동화를 끈 채 잠금과 쓰기 중지를 유지한다. 이전 이력이 없으면 검토한 최초 GitOps 커밋의 매니페스트와 기존 실행 digest를 사용해 수동 복구를 승인받는다. 태그만 있는 과거 ReplicaSet을 무조건 재사용하지 않는다. 기존 DB·아티팩트는 보존하고 재검증 전까지 후속 배포를 중단한다. 최초 고정은 Jenkins 게시 성공으로 기록하지 않는다.

추후 실제 이미지 변경은 일반 승인·잠금 외에 `CD_RECOVERY_PAIRS`의 `mlflow`에 승인 대상의 전체 개발 SHA와 변경 전 GitOps main 전체 SHA가 순서대로 필요하다. 두 버전의 DB·저장소 호환성과 이전 이미지 가용성을 확인하고 승인받은 조합만 사용한다. 실패 후 유휴 상태를 읽을 수 없거나 main이 다른 커밋으로 이동하면 자동 복구도 중단되므로 잠금을 유지하고 수동 복구로 넘긴다.

### Airflow와 작업 서비스 전환 순서

- 앱별로 위 비교를 수행한다. 미등록 앱의 stage는 자동 동기화가 없는 검토안이다. 비교 실패를 해결하기 전에는 수동 동기화도 진행하지 않는다. MLflow 최초 인수의 동일 digest 고정만 위의 전용 사전 검사 절차를 따른다.
- Airflow 비교에는 검토할 dev 커밋의 깨끗한 DAG 폴더를 사용한다. 공통 DAG 세 개를 실행하지 않고 소스와 GitOps 렌더링, 운영의 연결 원본을 대조한다. 차이가 있으면 운영 파일을 Git으로 역복사하지 않는다.
- #279는 기존 스케줄러의 `default,ml-trial-279`와 읽기 전용 `/opt/ml279/templates`만 유지한다.
  기존 DAG 전체 투영은 `airflow-dag`와 `trial-279-dag-source` 순서만 인정한다. 새 배포 원본은 #279의 DAG 2개와 템플릿 3개를 개별 투영한다.
  두 시험 ConfigMap은 외부 소유로 유지한다. 예상 외 구성, 파일 누락, #283 파일 손실, 일반 DAG 내용 차이와 실행별 설정 오류는 계속 차단한다.
  전환 전 시험 담당자와 기존 네임스페이스 권한, 공유 PVC, 출력 경로, 진행 중 작업을 확인한다. 실행 ID를 임의 지정하지 않는다.
- #283의 airflow-dag에서 .airflowignore, training-worker-283.yaml, common_model_retraining_283_1218.py, replay_automation_283_1218.py를 같은 이름으로 유지한다. 본체와 airflow-executor의 pod_template_file.yaml 모두 외부 네 파일과 관리 DAG 세 개를 분리해 투영해야 한다. DAG 컨테이너의 /opt/team-dags 마운트 누락, 경로 변경·중복·선택적 참조는 차단한다.
- 11-72부터 `airflow-training`의 `REPLAY_RUN_ID`, `REPLAY_FIRST_CUTOFF_UTC`, `REPLAY_INTERVAL_HOURS`를 Jenkins CD와 같은 ReplaySchedule 기준으로 검사한다. 재생기와 일 배치가 함께 쓰는 실행 ID에는 `base`, `current`, 양끝에 하이픈이 있는 값을 허용하지 않는다. `airflow-training`이 실행기 종류나 템플릿 경로를 덮어쓰면 차단한다. 실제 재생에서 정한 세 값과 마감 명세 필수 설정, 실험 ID를 외부에서 준비한다. `airflow.missing.*`은 키 누락, `airflow.invalid-training`은 실행 설정 오류, `airflow.runtime-override`는 관리 원본과 겹치는 설정을 뜻한다. 값은 로그에 기록하지 않는다.
- `airflow-task-release`를 별도 앱으로 먼저 대조한다. 등록되지 않았거나 `daily-task.yaml`의 재생 키가 외부 ConfigMap과 직접 연결되지 않으면 Airflow 전환을 중단한다. 스케줄러가 읽는 학습용 `pod_template_file.yaml`과 일 배치용 `daily-task.yaml`을 서로 대체하지 않는다.
- 수동 `reconcile`에서도 학습 이미지 digest와 전체 커밋, 출력 루트, 실행기 환경변수와 PVC를 대조한다. 스케줄러와 실행기에서 기존 `airflow-dag` 전체를 `/opt/team-dags`에 마운트한 경우에만 검토한 DAG 투영으로 변경할 수 있다. 다른 원본, 일부 파일 마운트, 손상된 투영은 `reconcile`도 차단한다. `airflow.executor-content`가 남으면 별도 검토를 거친다. 실제 실행 유휴 상태와 프로세스의 환경변수 반영 여부는 별도 CD 검사로 확인한다.
- Airflow는 시험 출력 경로, 스케줄러의 추가 네임스페이스 설정과 trial-279-templates를 별도 검토한다. 시험 종료와 작업 유휴를 확인하기 전에는 제거하지 않는다. 외부 airflow-training, airflow-dag와 #283 전용 파일을 유지한다. 기존 airflow-dag 또는 현재 투영된 airflow-managed-dags에서 공통 DAG 내용이 다르면 파일별 검토 전까지 차단한다. 공통 DAG와 실행기 이관은 고정 커밋 검토 후 별도 승인한다.
- airflow-task-release, replay, day-close는 실행용 Pod·Job을 생성하지 않고 ConfigMap 안의 템플릿과 digest를 비교한다. 누락되면 최초 등록 승인이 필요하다. 등록과 실제 실행은 분리한다.
- 워커와 MLflow는 가용 수, 이미지, 실행 인자, 환경변수 선언과 볼륨을 비교한다. Redis는 watcher도 함께 확인한다. 외부 실행 코드 해시와 별개로 다른 외부 설정, Secret과 Kafka 처리 상태는 별도 확인한다.
- Spark와 Delta가 0개면 정지 의도로 간주해 차단한다. 체크포인트, 실행 ID, 기존 드라이버, 처리 위치와 재개 승인을 별도로 확인한다. 비교를 통과해도 배포 잠금, 유휴 검사, 데이터 검증을 생략하지 않는다.

### 웹 설정 이관 확인

전환 전에는 위 compare 명령으로 유효값이 같은지 확인한다. 이관 후에는 아래처럼 참조도 검사한다.
enable은 웹 앱에서 참조 검사까지 통과해야 한다. reconcile은 기존 참조에서 이관할 수 있도록 유효값만 비교한다.

```bash
for app in frontend backend; do
  runtime_args=()
  case "$app" in
    frontend|redis-consumer|delta) runtime_args=(--runtime-hashes "$private_dir/$app-hashes.json") ;;
  esac
  python -B "$tool" compare --check-refs --app "$app" "${runtime_args[@]}" --live <(live_inputs "$app") --rendered <(rendered "$app") || break
done
```

| 대상 | GitOps로 통일할 설정 |
|---|---|
| Django | REC_HOME_EXPLORATION_ENABLED, SCREEN_BEHAVIOR_SCOPE의 직접 지정값을 해제하고 나머지 두 키와 함께 새 frontend-runtime을 개별 참조한다. |
| FastAPI | REC_HOME_EXPLORATION_ENABLED, REC_FALLBACK_LIVE_RUN_ID를 backend-runtime에서 개별 참조한다. 같은 ConfigMap 전체를 읽는 중복 envFrom만 제외하고 Secret 참조는 유지한다. |

기존 수동 설정의 이관은 별도 승인 후 앱별로 진행한다. 새 ConfigMap이 먼저 준비되어야 한다.
GitOps main의 렌더링 결과를 기준으로 변경을 검토하고 이전 파드와 ReplicaSet의 ConfigMap은 보존한다.
이미지, HPA, Secret은 이 정리의 변경 대상이 아니다. 참조 검사는 값이나 Secret 내용을 출력하지 않는다.
이 검사만으로 Argo CD의 전체 동기화 상태를 판정할 수 없다.

- 같은 값으로 envFrom에서 configMapKeyRef로 이동해도 비교할 수 있다. 직접 지정한 env가 우선한다.
  Secret 내부 값이나 실행 중 프로세스 환경, HTTP 응답, 체크포인트의 실제 데이터는 이 검사로 확인할 수 없다.
- #258 시험 중에는 차이를 유지한다. 종료 승인 후 API 탐색, Django 탐색과 화면 모드 순으로 원복한 뒤 다시 비교한다.
  기존 ConfigMap을 참조하는 파드와 ReplicaSet을 확인하기 전에는 삭제하지 않는다.
- Airflow는 리허설 출력 경로를 상시 경로와 구분하고 기존 학습 이미지·커밋 및 #283 입력을 보존한다.
  DAG와 실행기 투영 변경만 남았으면 수동 고정 SHA 비교안을 생성할 수 있다. 실제 반영은 작업 유휴와 DAG 검토 후 별도 승인한다.
  자동 동기화 활성화 전에는 투영까지 일치해야 한다.
- 피드백은 이미지, 명령, 인자, 환경변수, 마운트, PVC를 비교한다. 실제 교체 전 실행 ID·체크포인트를 별도 검증한다.
  비교 통과는 배포 승인이 아니다. 이 명령은 운영 설정이나 GitOps 파일을 변경하지 않는다.

### 기존 앱의 재정의 충돌 처리 (#379-10-1)

기존 앱 네 개는 일반 `stage`로 재정의를 지울 수 없다. 아래 순서는 로컬에서 검토용 패치만 생성한다.
실제 적용 전에 기존 앱과 실행 설정을 안전한 위치에 백업하고, 직접 배포와 main 변경을 중지한다.
저장소의 연결 성공 여부, 작업 잠금, 앱별 서비스 상태 및 롤백 가능성을 별도로 확인한다.
SHA는 원격 main과 대조한 전체 커밋을 사용한다. 검토 중 main이 이동하면 처음부터 다시 비교한다.

| 앱 | 전환 전에 보존하거나 확인할 내용 |
|---|---|
| backend | `pause`로 자동 동기화 정책만 제거하는 패치를 먼저 검토한다. 적용 후 재조회한다. 서비스 계정 토큰 자동 마운트 해제, /metrics 준비 검사, REC_FALLBACK_LIVE_RUN_ID의 실제 값과 backend-runtime 참조를 대조한다. |
| frontend | 이전 이미지 재정의와 실제 Django·정적 파일 복사 이미지를 구분한다. frontend-runtime 두 버전과 참조 중인 ReplicaSet을 확인하고 기존 ConfigMap을 삭제하지 않는다. |
| feedback-bronze-1216 | feedback 이미지와 실행 ID, 체크포인트, 입력 위치가 유지되는지 확인한다. 진행 중인 적재를 재시작하지 않는다. |
| airflow | 리허설 전용 ML_RETRAINING_OUTPUT_ROOT와 상시 경로를 구분한다. 재학습·일 배치가 유휴 상태인지 확인한다. 외부 airflow-training과 airflow-dag의 #283 파일 3개와 .airflowignore, 관리 대상 airflow-managed-dags, 실행기의 두 ConfigMap 투영과 학습 커밋을 대조한다. |

위 Bash 함수로 `apps | python -B "$tool" review --app "$app" --repo <(repo_status) --revision "$reviewed_sha"`를 실행한다.
백엔드의 `pause`도 같은 방식으로 출력한다. 기존 앱의 UID, spec, 비교 상태, 리소스 목록, 목표 정의와
GitOps 커밋을 묶은 `review_sha256`은 검토 대상을 식별한다. 이 해시는 사람의 승인이나 값의 동등성 검사 결과가 아니다.
실제 차이와 영향을 검토하고 승인받은 해시만 다음 단계에 사용한다. 자동으로 이어 붙이지 않는다.

```bash
runtime_args=()
case "$app" in
  frontend|redis-consumer|delta) runtime_args=(--runtime-hashes "$private_dir/$app-hashes.json") ;;
esac
apps | python -B "$tool" reconcile --app "$app" "${runtime_args[@]}" --repo <(repo_status) --revision "$reviewed_sha" --reviewed "$review_sha256" --live <(live_inputs "$app") --rendered <(rendered "$app")
```

출력은 UID·resourceVersion 검사를 거쳐 앱 spec을 한 번에 교체하는 JSON 패치다. 기존 dev 원본에서
재정의만 먼저 제거하지 않는다. GitOps 커밋을 고정하고 자동 동기화와 자동 삭제를 끈 상태로 비교한다.
이 단계에서 `audit`은 고정 SHA를 최종 main과 다른 원본으로 표시한다. OutOfSync이면 변경 내용을
다시 확인하고 별도 승인 전에는 동기화하지 않는다. 같은 SHA로 Synced / Healthy를 확인한 뒤
`stage --revision "$reviewed_sha"`에 동일한 앱과 저장소 인자를 주면 main으로 전환할 패치만 출력한다.
main 기준 재비교까지 마쳐야 위의 `enable`을 사용할 수 있다. 예상하지 못한 차이가 있으면 전환을 중지한다.

## 11-8 코드와 설정이 같은 dev 변경에 포함된 경우

GitOps 모드에서만 다음 기준을 사용한다. dev의 YAML 내용을 GitOps에 복사하지 않는다.
이미지가 새 환경변수나 설정을 요구하면 GitOps에서 먼저 호환 설정을 준비한다.
이 검사는 두 저장소의 설정 내용이 같은지 판정하지 않는다.

| 변경 | CI 및 후보 처리 |
|---|---|
| 코드 + 이관 대상 YAML/YML | 변경 파일 검사를 유지하고 검증된 이미지와 digest만 CD에 전달 |
| 이관 대상 YAML/YML만 | 검증 기록만 남기며 CD 후보 없음 |
| `argocd/gitops-main.yaml`, `argocd/release-lock.yaml`, `argocd/recovery-access.yaml`, `argocd/gitops-source-guard.yaml` | 제어 파일 4개를 별도로 검토하고 서비스 CI를 계속한다. 이 파일은 배포 후보에서 제외한다. |
| 일반 DAG 세 개 중 하나 이상 변경 | Airflow 검사 후 세 파일의 SHA-256을 한 후보에 기록. DAG 단독이면 이미지 빌드 없음 |
| 관리 밖 설정 또는 미등록 DAG 등 실행 파일이 매니페스트 규칙에 포함됨 | 단독 변경은 수동 검토로 기록하고 이미지 빌드와 섞이면 계획 단계에서 중단 |
| 이전 후보에 일반 DAG 외의 보류된 매니페스트가 있음 | 새 계획을 중단해 대기 대상을 임의로 소거하지 않음 |

GitOps 모드에서는 airflow/dags의 common_model_retraining.py, replay_automation.py,
rustfs_d_backup_daily.py를 한 단위로 관리한다. 줄바꿈은 LF로 통일한다. GitOps의
apps/airflow/dags에 같은 이름의 파일이 먼저 있어야 한다. 기존 외부 airflow-dag와 #283
파일은 쓰기 대상에서 제외한다. 미등록 파일과 섞인 변경은 수동 검토한다.

CI는 후보에 dev 커밋과 GitOps 기준 커밋, dags 해시를 넣는다. 대기 중 dev가 바뀌면 세 파일을 다시
검사하고 새 승인을 받는다. 승인·잠금·유휴 확인 이후 기존 GitOps 게시 경로를 사용한다.
배포 및 허용된 복구 후 스케줄러와 DAG 처리기의 마운트 해시를 비교한다. 실제 DAG 실행은 하지 않는다.
DAG 단독 배포는 기존 이미지의 성공 커밋을 변경하지 않는다. 최초 전환 전에 일 배치 템플릿,
일반 DAG ConfigMap 및 #283 외부 키를 확인한다. 설정 전환 과정에서 본체 재생성이 필요할 수 있다.

plan.json의 gitops_validation_files는 검증만 수행한 경로를 앱별로 기록한다.
gitops_manual_review는 별도 처리가 필요한 대상이다. 승인·잠금·대기 정책과
GitOps 비활성 모드의 후보 생성 규칙은 유지한다.

### 실시간 판정기 선택 배포 (#338)

GitOps에서 하나의 `data06` 게시 결과를 아래 범위에만 기록한다. 여러 변경과 대기 후보는 대상의 합집합을 사용한다.

| 변경 | data06 배포 후보 |
|---|---|
| live_decision.py, live_recovery.py | live-decision |
| redis_kafka.py, redis_recovery_ready.py | redis-consumer 및 같은 앱의 복구 워커 |
| reco/replay*.py, reco/kafka_replay.py, scripts/start*.sh | replay 템플릿 |
| 나머지 공통 입력, 전체 재빌드 | 세 대상 모두 |

다른 이미지의 빌드 규칙은 별도로 적용한다. 기존 dev 방식은 두 대상 일괄 검사를 유지한다.
CD는 읽기 전용 CI 성공 기록의 커밋·이미지·digest·빌드 번호와 전체 scope를 확인한 뒤 승인 범위를 좁힌다.
scope가 없는 이전 data06 후보는 현재 CI에서 재생성해야 한다. 부분 성공 시 검증된 서비스의 CD 기록만 갱신한다.

판정기 최초 인계 전에는 복제본 0을 유지한다. 인계 검사와 Jenkins CI·CD에는 실제 판정기 RUN_ID를
`CD_LIVE_DECISION_RUN_ID`로 지정한다. 재생·스트리밍용 `CD_REPLAY_RUN_ID`나 `CD_STREAM_RUN_ID`를 대신 사용하지 않는다.
판정기 ID가 없으면 최초 인계와 활성 상태 검사를 차단한다. 재생 ID만 바뀌면 판정기 승인 해시는 유지한다.
대기 중인 CD 후보는 기존 설정 변경 보호에 따라 다시 검토한다.

`argocd/live_guard.py window.json`으로 읽기 전용 검사용 인자를 확인한다.
실제 인계 전에는 같은 명령에 `--staged staged.yaml --verified-log check.log`를 추가해 대기 이미지와 동결 위치를 대조한다.
인계 검증과 최초 기동 절차는 GitOps의 apps/live-decision/README.md를 따른다.

Kafka 소유자 주소는 단일 Ready 판정기 파드의 `status.podIP` 또는 주소 변환 시 같은 파드의
`status.hostIP`와 대조한다. 파드 IP가 누락되거나 다른 노드 주소가 보고되면 차단한다.
호스트 주소만으로 같은 노드의 다른 프로세스를 구별할 수 없으므로 단일 그룹 멤버와 저널 파티션,
파드 UID 및 이미지 검사를 유지한다.

최초 인계 로그는 동결한 Spark 위치와 정확히 일치해야 한다. 이후 활성화 검사에서 처리 위치가
전진했다면 파티션 집합과 위치 합계, 보존 하한 및 최신 끝 위치를 확인한다. 한 파티션이라도
인계 위치보다 뒤처지거나 인계 위치가 보존 범위를 벗어나면 중단한다. 배포와 복구 전후의
저널 비교는 계속 동일한 위치를 요구한다.

최초 기동 후 `gitops_cutover.py enable` 계획이 승인 대상 리비전, 단일 파드, 기존 Spark 종료, Kafka 증빙을 확인하면
표준 오류에 CI_LIVE_ACTIVATION_SHA256을 출력한다. 검토 후 Jenkins CI의 보호된 설정에서만 CD_LIVE_DECISION_RUN_ID와 함께 지정한다.
해시는 실행 ID와 렌더링한 배포 구성을 묶는다. 이미지 버전은 기존 digest 검사와 CD 승인 절차로 별도 검증한다.
판정기 실행 ID나 배포 구조가 달라지면 재검토한다. 이전 판정기로 복귀할 때는 승인값도 제거한다.
검사 명령 자체는 배포, 승인값 등록, Argo CD 설정 변경을 수행하지 않는다.

기존 GitOps 14개 앱 구성도 검사할 수 있다. 판정기를 전환할 때는 소유권 목록과 apps/live-decision의
Kustomize 진입점, deployment.yaml의 단일 live-decision 컨테이너, Recreate 전략, 고정 digest가 필요하다.
기존 live-spark-decision은 복제본과 파드가 모두 0이어야 한다. 최초 enable에는 두 Deployment와 파드 목록,
--worker-evidence에 revision, uid, report(live_probe.py 결과), CD_STREAM_RUN_ID가 필요하다.
SSH 제한기의 새 조회·파드 검사 허용 여부와 제어 파일 검토 해시를 확인한 뒤 CI와 CD 양쪽에서
CD_GITOPS_IMAGE_APPS에 명시적으로 추가한다. CD_STREAM_ENABLED, 복구 호환 커밋 쌍, 승인과 잠금은 계속 적용한다.

판정기는 상태 토픽의 커밋된 contract와 cursor만 읽는다. 소비자 그룹에 참여하거나 오프셋을 커밋하지 않는다.
입력 지연이나 재생 중에는 대기한다. 상태 누락·중복 소유·실행 ID 불일치 시 배포를 차단한다.
배포 후 처리 위치가 달라졌거나 확인할 수 없으면 자동 복구를 중단하고 수동 확인한다. Kafka 데이터는 되감지 않는다.

### Argo CD 자체 설정 검토 (#379-2)

저장소 루트에서 `python3 -B infra/srcs/kubernetes/ci-cd/dispatcher/ci.py preflight --gitops-root <GitOps 체크아웃>`을 실행한다.
별도 전환 점검에서는 16개 앱 정의와 GitOps에 등록된 앱의 원본 주소, main 브랜치, 대상 네임스페이스, 동기화 정책, 소유권 목록과 Kustomize 진입 파일을 확인한다.
실제 CI는 추가로 원격 주소와 origin/main 커밋 일치, 작업 폴더 청결 여부를 검사한다. 로컬 검사만으로 클러스터의 동기화 상태를 확인할 수 없다.

GitOps 모드의 CI는 매번 위 네 파일의 경로와 SHA-256, 이번에 바뀐 경로를
`plan.json`의 `gitops_control_review`에 남긴다. 그 밖의 미등록 설정과 실행 파일은 종전 차단 규칙을 따른다.
검토자는 dev의 앱 원본, 배포 잠금 정책, 복구 권한과 원본 보호 정책을 대조한 뒤 검토한 버전의 `gitops_control_review.sha256`을
Jenkins의 신뢰된 CD 잡과 설정 반영 잡 환경변수 `CD_ARGOCD_REVIEWED_SHA256`에 등록한다.
CI나 후보가 이 값을 자동으로 설정하지 않는다. 최초 등록과 네 파일 중 하나라도 수정할 때마다 검토가 필요하다.

저장소 루트에서 `python3 -B infra/srcs/kubernetes/ci-cd/dispatcher/ci.py check-controls`로 값을 대조한다.
CRLF를 LF로 변환한 네 파일의 경로별 SHA-256을 키 오름차순의 공백 없는 JSON으로 묶어 다시 SHA-256을 계산한다.
환경변수가 없거나 다르면 종료 코드 3을 반환한다. GitOps 실제 배포에서는 승인 요청 전에 후보를 대기 상태로 두며
예약 실행도 다시 검사한다. 승인 후 쓰기 자격을 연결하기 전에도 검사한다. 별도 설정 반영 잡은 불일치 시 쓰기 전에 중단한다.
파일이 없거나 잘못된 경우에는 검사를 실패 처리한다. 이 절차는 앱 등록이나 잠금 리소스 적용을 수행하지 않는다.

## 11-9 GitOps 기준 커밋 대조와 재검사

CI는 GitOps 모드에서 호환성 검사에 사용한 main의 전체 SHA를 candidate.json의
gitops_revision으로 전달한다. 이 필드는 후보 및 CD 계획 양쪽의 해시에 포함되며 승인 카드에는 표시하지 않는다.
Discord 배포 승인 카드에는 배포 대상과 후보의 CI 검사 기록을 요약한다. 보류된 대상은 제외하고
검사 기록이 없으면 통과로 표시하지 않는다. 배포 승인과 배포 거절 버튼으로 결정한다.

실제 이미지 배포에는 기존 dev 방식과 GitOps 방식 모두 `CD_DISCORD_APPROVAL_ENABLED=true`가 필요하다.
봇 토큰은 `team5-cd-discord-bot`에 Secret text로 등록한다. 승인 서버와 채널은 `CD_DISCORD_GUILD_ID`,
`CD_DISCORD_CHANNEL_ID`, 담당자와 추가 승인자는 `CD_DISCORD_PRIMARY_APPROVER_ID`, `CD_DISCORD_APPROVER_IDS`로 지정한다.
버튼은 1시간 동안 유효하며 지정된 사람 중 첫 응답만 받는다. 거절하면 자동으로 다시 요청하지 않는다.
승인 요청이 처음 만료되면 다음 예약 실행에서 같은 후보와 배포 계획, 현재 dev, 설정과 유효 기간을 다시 확인한다.
검사를 통과하면 새 승인 요청을 한 번만 허용한다. 발송 직전에 재요청 사용 기록을 저장하며 재요청도 만료되거나
발송 결과가 불명확하면 검토 상태로 남긴다. 이전 버전에서 이미 검토 상태로 저장된 후보를 소급해서 발송하지 않는다.
승인 없이 배포하지 않는다. 동일한 대기 후보의 승인 재사용은 최초 승인 후 6시간 미만으로
제한한다. 반영 전 빌드 번호, 후보·계획 해시, 서버·채널, 현재 승인자와 승인 시각을 다시 확인한다.
승인된 계획의 dev 커밋을 유지하고, 이미지 배포의 용량·터널 검사에는 별도 GitOps 기준 커밋을 사용한다.
CI와 CD의 GitOps 모드가 다르면 배포 계획을 차단한다.

1. CD가 승인된 후보를 읽고 복제한 main의 HEAD와 비교한다. 기준이 다르면 앱 변경 전에 보류한다.
2. 변경을 게시하기 직전 또는 이미지가 이미 일치해 게시를 생략할 때도 원격 main을 재확인한다. 두 비교에서 불일치 시
   gitops-baseline-changed 기록을 남긴다. 배포가 이미 시작됐다면 일반 대기로 처리하지 않는다.
3. 변경 전 보류된 후보는 기존 CD 볼륨에 rebuild_only로 보존하고 이전 승인을 제거한다.
   다음 예약 검사에서 기존 재검사 요청 경로로 CI에 넘긴다. 같은 dev 커밋의 게시 영수증은
   재사용할 수 있지만 새 기준의 후보는 다시 승인해야 한다. 기존 요청 간격 제한은 유지한다.

기존 GitOps 기준이 없는 후보는 GitOps 전환 후 새 CI 후보로 갱신해야 한다.
이 절차는 GitOps 설정만 바뀌었을 때 새 배포를 시작하는 트리거는 제공하지 않는다.

## 배포 전 자동 복구 가능 여부 검사 (11-62)

Jenkins CD는 서비스별로 복구할 버전 조합을 사전에 확인한다. Discord 배포 승인과 별도로,
호환성을 확인한 조합만 Jenkins의 `CD_RECOVERY_PAIRS`에 JSON 객체로 기록한다.
키는 Argo CD Application 이름이고 값은 아래 순서의 전체 커밋 SHA 두 개다.

| 경로 | 첫 번째 SHA | 두 번째 SHA |
|---|---|---|
| GitOps 이미지·DAG | 승인된 개발 커밋 | CI에서 검증한 변경 전 GitOps main |
| GitOps 설정 | 승인된 config-review 제안 커밋 | 변경 전 GitOps main |
| 기존 dev 직접 동기화 | 승인된 개발 커밋 | 각 앱의 마지막 Argo CD 배포 이력 |

- `frontend`, `backend`, `cart-worker`, `conversion-request-worker`, `airflow-task-release`,
  `replay`, `day-close`는 별도 버전 조합 없이 기존 복구 검사를 사용한다.
  ML 학습 이미지와 DAG는 `airflow`에 포함된다. `airflow-worker-release`는 별도 승인 키가 아니다.
- GitOps에서는 임시 복제본의 변경을 계산한다. 새 커밋이 필요하면 함께 복구할 앱을 전부 확인한다.
  배포에서 제외한 앱과 GitOps 변경이 전혀 없는 실행에는 이 조건을 적용하지 않는다.
  복수 GitOps 이미지 후보는 서비스별로 먼저 확인한다. 예를 들어 ML 복구 조합이 없으면 Airflow를 보류하고 프론트는 자체 검사를 통과한 경우에만 배포한다.
- 필요한 조합이 누락되거나 순서가 다르거나 JSON이 잘못되면 ConfigMap 복구, 서비스 잠금, 워커 중지 요청,
  원격 반영 전에 차단한다. 이미지·DAG 후보는 `deployment.jsonl`에 `recovery-blocked`를 남긴다.
  대기 후보 관리가 켜져 있으면 해당 후보를 `review`에 보존하고 승인을 폐기한다.
  호환성을 확인한 뒤 올바른 버전 조합으로 다시 등록하고 새로 승인해야 한다.
- 잠금 후 GitOps 게시 전 또는 직접 배포의 스냅샷 저장 시점과 실제 복구 시점에도 조합을 재확인한다.
  사전 검사 통과 후에도 체크포인트가 바뀌거나 학습 잠금 또는 원격 이력을 확인할 수 없으면
  복구가 중단될 수 있다. 작업 상태나 실제 복구 결과를 승인 값만으로 보장하지 않는다.

## GitOps 서비스별 배포와 제한된 상태 조회

일반 GitOps 배포는 최신 dev의 CI 후보에 포함된 대상으로 계획과 승인을 만든다.
이전 대기 목록에만 있는 대상은 그대로 남긴다. Airflow DAG와 관련 이미지가
함께 대기할 때는 같은 후보에서 확인한다. 배포와 복구 검증이 끝나면 실제로
완료한 대상만 대기 목록에서 빼고, 남은 대상은 다음 재검사에서 확인한다.

재검사는 CI 성공 기록에서 최신 dev와 같은 커밋, 이미지, 서비스가 확인된
게시 결과를 재사용한다. 다른 커밋의 이미지나 확인할 수 없는 조합은 다시
검증한다. 현재 후보와 계획, GitOps 기준 및 Discord 승인 검사는 그대로 적용한다.
Jenkins에서 배포가 없거나 재검사로 넘긴 실행은 NOT_BUILT, 일부 대상만 완료한
실행은 UNSTABLE로 표시한다.

Discord 승인과 대기 티켓은 원래 계획 전체에 바인딩한다. 복수 앱의 일반 GitOps 이미지 배포에서만
서비스별 정책, 잠금에 필요한 유휴 상태, Argo 기준 버전과 복구 호환성을 확인한다.
Airflow와 태스크 템플릿, Spark 판정과 Delta는 각각 한 단위다. 운영 중지나 제외 정책은 유지한다.
허용된 앱만 임시 복제본에 반영하고 잠금 안에서 다시 검사한다. 공통 승인, Git 기준 버전,
잠금 또는 게시 직전 재검사가 실패하면 게시하지 않는다. 설정 변경과 기존 직접 배포에는 분할을 적용하지 않는다.

- `deployment.jsonl`의 `service-held`와 `service-scope`에서 보류 사유와 승인 계획 해시를 확인한다.
- 게시 후 일부 단위의 검증만 실패하면 해당 앱 경로만 이전 트리로 복원하는 후속 커밋을 만든다.
  복구 검사, 기준 커밋, 앱 UID와 잠금을 재확인하고 새 커밋에서 유지한 앱도 다시 검증한다.
  공통 검사 실패 시 전체 복구 절차를 사용한다. 결과가 불확실하면 성공 기록을 쓰지 않고 잠금을 유지한다.
- 일부만 완료되면 Jenkins는 `UNSTABLE`로 표시한다. `partial.json`에는 남은 이미지 대상과 DAG가 들어간다.
  원래 승인은 폐기한다. WAIT만 남으면 예약 재검사에서 기준을 갱신하고 BLOCK 또는 복구 대상은 검토를 기다린다.
  새 배포에는 새 승인이 필요하다.

### 제한기 사본 교체 준비

승인된 소스 체크아웃에서 아래 명령으로 검토용 새 디렉터리를 만든다. 원본 제한기는 저장소 밖에 보관한다.

```sh
python3 argocd/prepare_probe_bundle.py /path/to/reviewed/dispatch.py /path/to/new-review-dir
```

병합 전에는 위 명령에 `--dev <82cd646a의 argocd 폴더>`를 추가한다. 전환 기간에는
지문이 고정된 dev 검사 두 개를 별도 파일로 읽고, 입력 본문과 완전히 같을 때만 실행한다.
기존 잡이 종료되고 새 버전으로 전환한 뒤에는 백업한 원본에서 옵션 없이 다시 생성해 호환 분기를 제거한다.

기존 제한기의 SHA-256이 일치해야 한다. 출력 해시와 변경분을 검토하고 서버의 기존 파일과 권한을 보존한 뒤
별도 승인으로 제한기와 검사 파일 세 개를 같은 버전으로 교체한다. 이 도구는 서버에 설치하지 않는다.
Redis 파일 확인은 컨슈머와 감시기의 고정된 컨테이너 및 소유 관계가 확인된 파드만 허용한다.
`ssh-denied-or-probe-failed`는 명령 거부와 검사 내부 오류를 구분할 수 없는 응답이다.
서버 사본과 Jenkins 파일의 LF 기준 해시부터 비교한다. 임의 명령이나 검증 생략으로 대체하지 않는다.

## 11-10 API·ML 이미지 재사용 시 호환성 검사

CI 계획에서 builds는 새로 빌드할 이미지 목록이고 leaders는 Jenkins가 실행할 검사 그룹의 대표 목록이다.
두 목록을 구분해 같은 dev 커밋의 게시 영수증을 재사용할 때도 현재 기준과의 호환성을 확인한다.

| API·ML 대상 | 실행 방식 |
|---|---|
| 한쪽 또는 양쪽을 신규 빌드 | 새 이미지와 나머지 이미지를 같은 에이전트에서 한 번 검사 |
| 한쪽만 재사용 | 재사용 digest와 현재 배포 원본의 상대 digest로 한 번 검사 |
| 양쪽 재사용 | 두 영수증의 digest로 한 번 검사 |
| 둘 다 대상에서 제외 | 호환성 검사 생략 |

재사용만 할 때는 backend 에이전트에서 두 이미지를 digest로 가져온다. 이 그룹은 이미지를 다시 빌드하거나 게시하지 않는다.
검사에는 check-model-compatibility.sh --http를 사용한다. 검사 쌍이 불완전하거나 검사가 실패·누락되면
Jenkins는 배포 후보를 만들지 않는다. 이 단계는 다른 이미지 그룹의 게시 순서를 변경하지 않는다.

## 11-11 미배포 이미지 자동 수집

CD 에이전트는 기존 team5-cd-success 외에 team5-ci-success를 /var/lib/team5-published에
읽기 전용으로 연결한다. 두 PVC는 같은 노드에 있어야 한다. CI에는 CD 기록 쓰기 권한을 주지 않는다.

- GitOps, CD 적용, 예약 재검사, Discord 승인 기능이 활성화되고 CD_SPARK_PROFILE이
  spark-nov-full인 경우 기존 약 5분 주기 CD 검사에서 동작한다. 기존 후보가 있으면 그 처리만 수행한다.
  거절·복구 검토·적용 중인 기록은 별도 수집으로 우회하지 않는다. 전환을 마친 앱에 속한 대상만 재검사한다.
- 서비스별 CI 성공 digest가 CD와 같으면 제외한다. CD 기록이 없거나 다른 digest의 CD 기록보다
  CI 기록이 나중이면 수집한다. 운영 기준 인수 때 pending으로 확인한 정확한 CI 기록은 이 시간 비교에서 제외한다. 두 잡의 빌드 번호는 비교하지 않는다. 이후의 복구·설정 동기화를
  덮어쓰지 않도록 CD 시각이 같거나 더 늦으면 제외한다. 두 에이전트의 시계가 동기화돼 있어야 한다.
- 기존 spark 프로필은 제외한다. 스트리밍 비활성 시 보호 대상도 제외한다. 설정 변경만으로는 이미지 요청을 만들지 않는다.
- 누락된 서비스 목록을 pending-rebuild.json으로 작성해 기존 CD_CARRY_JSON 경로로 team5-ci에 전달한다.
  같은 dev 커밋의 검증된 digest만 재사용한다. 과거 커밋의 대상은 최신 dev에서 다시 검사·빌드한다.
  CI는 services.yaml의 이미지별 전체 대상 계약을 유지하므로 같은 이미지를 공유하는 서비스도 다시 검사한다.
- CD 볼륨의 catchup-request.json은 동일 요청의 15분 재시도 제한에만 사용한다. 실제 반영 여부는
  매번 성공 기록으로 판단한다. 정상적인 후보 전달에는 CI_PUBLISH_ENABLED와 CD_TRIGGER_ENABLED도 필요하다.
  두 플래그가 꺼져 있으면 재검사 요청이 반복될 수 있다. 수집 자체는 배포 성공 기록이나 승인을 만들지 않는다.

## CD 중단 중 누락된 Airflow DAG 수집 (11-20)

기존 두 PVC의 success.json에서 최상위 dags는 관리 DAG 세 파일의 SHA-256, dev 커밋,
해당 잡의 빌드 번호와 UTC 시각을 기록한다. 이미지 services와 한 번에 저장하며,
이미지만 갱신해도 기존 DAG 기록은 유지한다. #283 전용 DAG와 외부 ConfigMap은 제외한다.

- CI는 GitOps 후보의 Airflow 검사와 체크아웃 해시를 확인하고 CD 전달 전에 기록한다.
  CD는 승인된 계획과 일치하는 dag-projection, verified, release-complete 증거가 필요하다.
  대기 또는 실패한 배포는 DAG 성공 기록을 갱신하지 않는다.
- Airflow 전환 후 11-11과 동일한 조건에서 CI에만 기록이 있거나, 두 해시 묶음이 다르고 CI가 더 최신이면
  이미지가 없어도 manifests에 airflow를 넣는다. 이전 파일을 복사하지 않고 최신 dev에서
  다시 검사한 뒤 새 승인을 받는다. 기존 대기·거절 기록 및 15분 재요청 제한은 유지한다.
- 기존 이미지 전용 기록도 읽을 수 있다. 이 기능 적용 전에 CI에서 기록하지 못한 DAG는
  자동으로 추정하지 않는다. 최초 기준이 필요하면 세 파일을 포함한 검증 후보를 먼저 만든다.

## 배포 이력이 비어 있는 웹 서비스의 복구 원본 (11-34)

- 일반 배포 이력이 있으면 기존 검증을 그대로 적용한다. 이력이 있지만 원본이 다를 때는
  마지막 동기화 기록으로 우회하지 않는다. 현재 `status.sync.revision`은 비교 기준으로만 사용한다.
- 이력이 비었을 때 frontend, backend, cloudflared의 완료된 `Succeeded` 동기화만 검토한다.
  `operationState.syncResult.revision`의 전체 커밋과 저장소·브랜치·경로를 확인한다.
  일반적으로 동기화 결과가 `default`에서 `Synced`로 확인한 개별 ConfigMap만 허용한다.
  실패·진행 중·모의 동기화와 여러 원본은 배제한다. Jenkins와 SSH 서버 양쪽에서 검사한다.
- 최초 기준 예외는 엔코아 dev의 `058ed6fb2b11f3194eab878c088db807b635df12`에 한정한다.
  이전 대조 기록과 같은 버전의 `frontend-runtime-49t96gmdft`, `frontend-envoy-97gt274cg9`,
  `cloudflared-envoy-9hkgdcmtmh`는 해당 앱의 마지막 성공 커밋이 일치할 때만 개별 결과 누락을
  허용한다. [복구 모듈](argocd/configmap_recovery.py)의 전체 SHA-256은 해당 커밋을 로컬에서
  렌더링해 계산했다. 복구 시 다시 렌더링한 data·binaryData 해시까지 일치해야 한다.
  이 예외는 GitOps main으로 이전되지 않는다. 설정값은 별도 파일로 저장하지 않는다.
- `configmap-last-sync`는 복구 원본을 선택했다는 기록이다. 실제 생성과 재조회 성공은
  `configmap-restored`로 구분한다. 원본을 확인할 수 없으면 11-30의 차단·경고 기준을 따른다.
- #379 통합 후 `dispatcher/ci.py`의 `CONTROL_FILES`에 다른 제어 파일과 함께
  `infra/srcs/kubernetes/ci-cd/argocd/recovery-access.yaml`을 포함해 검토 해시를 다시 계산한다.
  해당 권한 파일을 서비스 자동 동기화 대상으로 등록하지 않는다. 기존 검토 해시를 재사용하지 않는다.

## 웹 ConfigMap 복구용 SSH와 권한 (11-33)

승인된 CD의 frontend, backend, cloudflared 복구 검사에서만 기존 배포 키와 검증된 호스트 키를
사용해 `team5-recovery`로 접속한다. 검사 종료나 실패 시 기존 SSH 계정을 사용한다. 별도 계정이
준비되지 않으면 해당 검사는 실패한다. 기존 배포 계정으로 우회하지 않는다. Redis와 일반 배포
명령은 기존 경로에 남는다. 이 구성만으로 일반 CD의 SSH 제한이 해제되지는 않는다.

운영 적용 전 별도 승인이 필요하다. 다음 구성은 저장소에만 두며 자동 설치하지 않는다.

1. [권한 정의](argocd/recovery-access.yaml)의 ServiceAccount와 Role, 검증 정책과 바인딩을 먼저
   준비한다. Kubernetes RBAC만으로 create의 이름을 제한할 수 없어 정책이 필요하다.
   정책 컴파일 및 허용·거부 검증 후 RoleBinding을 마지막에 연결한다. 기본 네임스페이스에서
   ConfigMap get·create, 잠금 하나의 patch, Deployment 세 개 get, Pod·ReplicaSet list만 허용한다.
   목록 조회 범위와 생성 원본은 [SSH 프로그램](argocd/recovery_ssh.py)에서도 제한한다.
2. 전용 계정에는 관리자 그룹·sudo·비밀번호 로그인을 허용하지 않는다. 서버 관리자 소유의 읽기 전용
   경로에 검토한 저장소와 Python 의존성을 배치한다. 전용 계정의 유일한 허용 키에 다음 제한을 둔다.
   경로는 예시이며 기존 배포 계정의 키 설정은 유지한다.

   ```text
   restrict,command="/opt/team5/venv/bin/python -EsB /opt/team5/repo/infra/srcs/kubernetes/ci-cd/argocd/recovery_ssh.py" <검증된 Jenkins 배포 공개키>
   ```

3. 서버의 `/usr/bin/kubectl`과 `/usr/local/bin/argocd` 경로를 확인한다.
   `/etc/team5/recovery.kubeconfig`는 `ci-cd/team5-cm-recovery` 전용으로,
   `/etc/team5/recovery.argocd`는 세 Application의 get과 이력 조회만 가능한 계정으로 구성한다.
   인증 파일은 저장소에 두지 않는다. SSH 환경변수 주입과 사용자 시작 스크립트를 금지한다.
4. 서버는 조회 시 강제 새로고침을 생략한다. 비교 리비전이 다르면 중단한다. 잠금은 서비스별
   원자적 변경만 허용한다. `team5-configmap-recover` 요청은 배포 이력과 현재 참조를 다시 대조한다.
   임의 YAML, 셸, exec, Secret 조회, sync, 삭제와 기존 설정 덮어쓰기는 허용하지 않는다.
   승인 확인은 Jenkins가 담당한다. 배포 키 접근 권한은 신뢰된 CD 잡에만 부여한다.

## 누락된 ConfigMap 자동 복구 (11-30)

[복구 단계](argocd/configmap_recovery.py)는 Jenkins CD의 배포 전 검사에서만 실행한다.
`CD_APPLY_ENABLED`와 `CD_DISCORD_APPROVAL_ENABLED`가 모두 `true`이고 해당 배포 계획에
유효한 승인이 있어야 한다. 기존 CD와 GitOps 이미지·설정 배포에서 서비스 상태 검사 전에
실행한다. 복구가 끝나도 기존 배포 정책과 11-29 검사를 모두 통과해야 배포를 계속할 수 있다.

- `default`의 대상 Deployment, 아직 종료되지 않은 파드, 소유 ReplicaSet의 필수 참조만 확인한다.
  frontend의 runtime·Envoy, backend의 runtime·추천 판정, cloudflared의 Envoy, 기존 CD의
  redis-consumer 복구 스크립트처럼 버전이 이름에 포함된 항목만 복구한다. GitOps Redis의
  외부 마운트, 고정 이름, 선택 참조와 Secret은 자동 생성하지 않는다.
- 대상 Application의 저장소·경로·브랜치와 현재 리비전을 확인한다. 같은 원본의 Argo CD 배포
  이력을 최신순으로 렌더링하고, 해당 Deployment가 같은 이름을 참조하고 필요한 키가 있는
  ConfigMap만 사용한다. 추천 판정은 파일 해시 앞 12자리도 이름과 대조한다.
  원본이 없는 필수 설정은 차단한다. 복제 수가 0인 이전 ReplicaSet만 참조하고 복구할 원본이
  없으면 `configmap-no-source`에 경고를 남긴다. 현재 값을 과거 이름으로 복사하지 않는다.
- 서비스 잠금 안에서 승인, 애플리케이션과 배포 대상, 참조를 다시 확인한다. 기존 객체를 수정하거나
  삭제하지 않는다. 생성 전 다른 작업이 복구한 경우와 생성 직후에는 키 및 data·binaryData의
  SHA-256을 대조한다. 삭제 중이거나 생성이 거절되거나 내용이 다르면 중단한다.
  성공 기록 `configmap-restored`에는 이름, 원본 커밋과 내용 해시만 남기고 설정값은 기록하지 않는다.
- CD 계정에는 지정된 앱의 배포 이력과 해당 리비전의 매니페스트 조회, 11-29의 읽기 권한,
  `default`에서 대상 ConfigMap을 생성할 권한이 필요하다. 이 코드는 권한을 부여하지 않는다.
  이력에서 찾을 수 없는 설정은 검증된 별도 원본으로 복구한 후 다시 검사한다.

## 배포 중 ConfigMap 보존과 복구 확인 (11-29)

- 엔코아의 frontend, backend, cloudflared, redis-consumer는 Kustomize가 생성하는 해시 이름의
  ConfigMap에 [Prune=false](https://argo-cd.readthedocs.io/en/stable/user-guide/sync-options/)와
  [IgnoreExtraneous](https://argo-cd.readthedocs.io/en/stable/user-guide/compare-options/)를 붙인다.
  Argo CD 동기화 시 이전 버전을 남기고, 이전 버전이 남았다는 이유만으로 앱이 OutOfSync로
  표시되지 않게 한다. 현재 매니페스트에서 이미 빠진 기존 객체에는 소급 적용되지 않는다.
  별도 GitOps 저장소는 이번 변경 대상에서 제외되며 기존 GitOps CD는 자동 prune이 꺼져야 진행한다.
- Jenkins CD의 Deployment 검사는 default 네임스페이스에서 대상 Deployment, 셀렉터에 맞는
  파드, 해당 Deployment UID 소유의 ReplicaSet을 읽는다. CD 계정에 ReplicaSet 목록 조회와
  참조된 ConfigMap 조회 권한이 필요하다. 종료 중인 파드도 완료 전까지 포함한다.
  일반·초기화 컨테이너의 env, envFrom, 볼륨과 projected 볼륨에서 참조 이름과 필요한 키를 확인한다.
- 변경 전 필수 참조 누락, 삭제 진행 중, 조회 실패는 배포를 막는다. 희망·현재 복제 수가 모두 0인
  ReplicaSet만 참조하는 설정이 처음부터 빠져 있으면 `unavailableHistory`에 경고로 기록한다.
  해당 이력은 복구 가능한 것으로 간주하지 않는다. 선택 참조의 최초 누락도 별도로 기록한다.
- 변경 직전에는 배포 전까지 존재한 ConfigMap과 키가 그대로 있는지 다시 확인한다. 현재 Deployment가
  사용하는 설정의 내용이 바뀌어도 중단한다. 배포 뒤에는 ReplicaSet 교체 여부와 관계없이
  보호 목록을 다시 확인한다. 이때 정상적인 새 해시 이름은 허용한다.
- 복구 뒤에는 이미지와 서비스 응답 외에 현재 Deployment의 ConfigMap 이름과 data·binaryData의
  SHA-256을 배포 전과 대조한다. 검증에 실패하면 기존 수동 복구·잠금 유지 절차를 따른다.
  `.ci-results/deployment.jsonl`에서 `configmap-retention`, `configmap-changed`를 확인한다.
  원문 값과 Secret 내용은 기록하지 않는다.
- 11-29 보존 검사는 읽기 전용이다. 누락된 버전의 자동 복구는 11-30 절을 따른다. 수동 삭제와 Jenkins를 우회한 작업을
  차단하는 클러스터 정책은 별도다. 자동 복구 범위 밖의 누락은 기존 배포 리비전에서 원래 이름과 내용을 확인한 뒤
  승인된 절차로 복원하고 다시 검사한다. 사용하지 않는 이전 설정의 정리도 별도 작업이다.

## 프론트·백엔드 환경변수 충돌 검사 (11-28)

Jenkins CD는 frontend와 backend의 배포 잠금 전과 변경 직전에 같은 정책을 실행한다.
기존 CD는 배포 커밋, GitOps 이미지 배포는 기준 main 커밋, 설정 배포는 승인된 제안 커밋을
Argo CD에서 렌더링한다. 같은 응답에서 Deployment, HPA, ConfigMap을 가져와 default 네임스페이스의
현재 Deployment 파드 템플릿과 대조한다.

- 일반 컨테이너와 초기화 컨테이너를 구분하고 이름이 같은 컨테이너끼리 비교한다.
  `envFrom.configMapRef`는 생성된 ConfigMap 이름과 접두사를 적용한 키를 사용한다.
  `valueFrom.configMapKeyRef`는 컨테이너 안의 환경변수 이름을 사용한다.
- 운영 또는 렌더링 결과의 `env`에 해당 이름의 직접 지정값이 있으면 `unsafe:config_env_clear`로
  배포를 차단한다. 빈 값이나 현재 설정과 같은 값도 이후 변경을 가릴 수 있다.
  ConfigMap을 정상 참조하는 `valueFrom`과 무관한 환경변수는 충돌로 세지 않는다.
- `envFrom` 대상 ConfigMap을 렌더링 결과에서 식별할 수 없거나 Deployment 조회가 실패하면
  `unknown:config_env_clear`로 차단한다. 충돌 시 `.ci-results/deployment.jsonl`의
  `config-env-conflict` 이벤트에서 앱, 리비전, 출처(live 또는 rendered), 컨테이너, 변수명,
  ConfigMap 이름·키와 참조 방식을 확인한다. 환경변수 값은 기록하지 않는다.
- 직접 지정값과 Argo CD의 Kustomize 패치를 확인하고 관리 원본을 정리한 뒤 재검사한다.
  검사 자체는 설정을 삭제하거나 파드를 재시작하지 않는다. Jenkins를 거치지 않는
  Argo CD 자체 자동 동기화는 이 검사로 차단되지 않는다.

## Airflow 실행별 설정 사전 검사 (11-16-7)

Jenkins CD의 rollout.py와 설정 배포의 config_release.py는 공통 policy_checks.enforce를 사용한다.
airflow(본체, 학습 이미지, 일반 DAG 포함) 또는 airflow-task-release가 대상일 때 잠금 전과
변경 반영 직전에 검사한다. 다른 앱은 Airflow 잠금을 공유해도 이 환경변수 검사를 추가하지 않는다.

| 판정 항목 | 조건 |
| --- | --- |
| runtime_ok | airflow-training의 재생 ID, UTC 첫 마감과 주기가 ReplaySchedule 기준에 맞고 마감 명세 필수 값이 1이며 MLflow 실험 ID가 있다. 고정 입력이 있으면 경로와 소문자 SHA-256 쌍이 필요하다. airflow-config와 외부 설정의 관리 항목이 겹치지 않는다. |
| output_ok | airflow-config의 ML_RETRAINING_OUTPUT_ROOT가 /opt/airflow/shared/retraining과 일치한다. 이전 리허설 경로는 별도 전환이 필요하다. |
| env_current | 스케줄러와 DAG 처리기 각각의 선택된 실행별 환경변수 및 출력 루트가 ConfigMap과 일치한다. |

**11-111 재학습 자료 목록**

자료 목록 지원 코드가 들어간 학습 이미지와 외부 `airflow-training` 설정을 함께 확인한다.
`dev` 병합이나 이미지 게시만으로 실행별 설정과 PVC의 입력 파일이 생성되지는 않는다.

| 사용 방식 | 외부 설정 |
| --- | --- |
| 기존 마감별 요청 | 아래 세 키를 모두 생략한다. 기존 재생 일정과 입력 검사를 유지한다. |
| 자료 목록을 갱신할 때 | `ML_REPLAY_MATERIALS_PATH`와 `ML_REPLAY_MATERIALS_SHA256_PATH`에 목록과 별도 체크섬 파일의 절대 경로를 지정한다. |
| 목록 내용을 고정할 때 | `ML_REPLAY_MATERIALS_PATH`와 `ML_REPLAY_MATERIALS_SHA256`에 목록 경로와 소문자 16진수 64자리 해시를 지정한다. |

목록 방식은 `scheduled_replay.due_cutoff`의 첫 마감인 2019-11-27 00시 UTC와 6시간 주기를 사용한다.
기본 경로는 `/opt/airflow/shared/retraining` 아래다. 두 고정 입력 경로가 모두 있으면
`cutoff_inputs._mount`와 같이 출력 루트와 입력 경로의 공통 범위를 사용하되 `/opt/airflow/shared` 안으로 제한한다.
경로 이탈, 비어 있는 키, 목록과 체크섬 파일의 경로 중복 및 두 체크섬 방식의 혼용은 차단한다.

CI는 GitOps 렌더링 결과에서 이 키를 직접 지정하는지와 `envFrom` 출처를 검사한다.
CD는 외부 설정과 실행 환경을 대조하고 Secret 키 이름이 설정과 충돌하는지도 확인한다.
목록 내용, 실제 체크섬 파일 및 모델 버전의 일치는 목록을 지원하는 학습 코드가 실행 시 확인한다.
경로를 그대로 두고 목록을 갱신할 때는 기존 체크섬 파일을 먼저 회수하고,
검토한 목록을 원자적으로 교체한 뒤 새 체크섬 파일을 마지막에 게시한다.

GitOps validation/airflow-ml/check_runtime.py와 같은 기준을 엔코아의 신뢰된 체크아웃에서 검사한다.
CD 자격 증명으로 외부 저장소의 코드를 실행하지 않는다. 두 검사 기준이 바뀌면 합성 입력으로 다시 대조한다.
ConfigMap 조회는 허용된 키만 요청하고 컨테이너는 지정한 값의 요약 해시만 반환한다.
배포 기록에는 값과 해시를 남기지 않는다. Airflow 네임스페이스의 ConfigMap 읽기 및 기존 파드 검사 권한이 필요하다.

환경 설정이 다르거나 확인할 수 없으면 BLOCK이다. 나머지 검사에 문제가 없고 실행·대기 중인
재학습, DAG, 태스크 또는 재생이 있으면 WAIT이다. 최신 설정과 유휴 상태를 다시 확인하기 전에는
배포하지 않는다. 기존 리허설 작업 확인, 경로 전환, 파드 환경 갱신은 자동으로 수행하지 않는다.
명세 파일 내용, PVC 데이터, 실제 모델 동작은 이 사전 검사 범위에 포함되지 않는다.

## 11-13 GitOps 설정 검토

GitOps main에서 config-review 브랜치를 분기하고 기존 설정만 수정한다. 관리자가 엔코아 dev의
argocd/config-review/Jenkinsfile을 별도 검토 잡에 등록한다. 깨끗한 일회용 gitops-review 에이전트에
Git, kubectl, Python 3.12, dispatcher/requirements.txt, argocd/requirements-discord.txt 의존성이 필요하다.
Git CLI와 team5-gitops-main-read-https 읽기 자격 증명을 사용한다. 제안 브랜치 코드는 실행하지 않는다.

기존 ConfigMap 데이터·생성기 값, Envoy YAML 구조, HPA 복제 범위, Deployment 리소스·프로브 시간만
제한적으로 검토한다. 새 파일, 삭제, 이미지·릴리스 설정·Secret·리소스 식별자 변경 및 원격 참조 추가는 차단한다.
두 버전을 kubectl kustomize로 렌더링하며 서버 스키마, Envoy 동작, 값 내부의 모든 민감정보는 판별하지 못한다.
비밀값은 저장소에 넣지 않는다. 후보와 계획에는 경로와 해시만 남기고 설정값을 싣지 않는다.

CD_DISCORD_APPROVAL_ENABLED가 true일 때만 기존 봇과 승인자 설정을 사용한다. 꺼져 있으면 검사만 완료한다.
승인 뒤 두 브랜치를 다시 읽어 동일한 SHA와 계획인지 확인한다. 거절·만료·변경 시 새 검토가 필요하다.
승인 증빙은 config-approved.json이다. 기본 검토 모드는 main을 변경하지 않는다.
기존 이미지 CD 후보와 혼용하지 않는다. main 직접 변경은 이 검사로 막을 수 없다.

## 11-13-1 설정 배포 및 복구

관리자가 신뢰하는 dev 전용 검토 잡에만 쓰기 단계를 허용한다. 검토 잡 시작은 별도이며 설정 브랜치의
새 커밋이 자동으로 잡을 시작하지 않는다. CD_CONFIG_APPLY_ENABLED(기본 꺼짐), CD_GITOPS_ENABLED,
CD_APPLY_ENABLED, CD_DISCORD_APPROVAL_ENABLED 네 값이 모두 true일 때 Discord에 설정 배포 승인을 요청한다.
검토 전용 승인은 사용할 수 없다. 배포 단계는 수동 또는 SCM 실행에서만 열리고 Git·SSH 클라이언트와
team5-gitops-main-write, argocd-deploy-ssh, argocd-deploy-known-hosts가 필요하다. 작업자에게 잡 구성이나 Replay 권한을 주지 않는다.

현재 frontend, backend, cloudflared만 설정을 반영한다. cart-worker, conversion-request-worker, mlflow는 전환 후 지원한다. 고정 이름 ConfigMap 내용 변경은
재로딩 확인이 필요해 차단한다. 생성형 ConfigMap은 새 이름이 Deployment 템플릿에 반영돼야 한다.
Cloudflare와 MLflow는 `CD_RECOVERY_PAIRS`의 해당 서비스 키에 `[제안 SHA, 기존 main SHA]`가 필요하다.
Cloudflare 이중화 조건을 충족하지 못하면 제안 SHA 기준 `CD_TUNNEL_WINDOW`도 필요하다. 나머지 서비스는 설정만으로 배포하지 않는다.

승인 후 다시 렌더링하고 dev, main, config-review SHA와 승인자·채널·빌드·6시간 유효 기간을 검사한다.
기존 서비스 잠금과 워커 처리 완료 정책을 적용하고 반영 직전 승인과 원격 SHA를 다시 확인한다.
대기 시 쓰기 전에 중단하며 새 검토 실행이 필요하다. 승인된 트리를 main 직계 자식으로 반영한다.
이후 config-review 작업은 최신 main을 병합한 상태에서 시작한다. 검토 브랜치는 자동 수정하지 않는다.

Argo CD 동기화와 서비스 검사 실패 시 해당 커밋이 여전히 main이고 복구 조건이 맞으면 기존 트리로
복원 커밋을 추가한 뒤 재검증한다. 동시 변경, 전송 결과 불명, 복구 실패 시 잠금을 유지한다.
deployment.jsonl의 gitops-restored, manual-recovery, lock-retained와 Git·Argo 상태를 대조한다.
복구 성공도 원래 배포는 실패로 기록한다. 이미지 배포 성공 PVC는 갱신하지 않는다.

## 11-14 외부 ConfigMap 및 Secret 검사

엔코아 루트에서 python -B infra/srcs/kubernetes/ci-cd/argocd/external_refs.py <GitOps 로컬 경로>로
전체 앱을 렌더링한다. PyYAML과 kubectl kustomize가 필요하다. 최초 airflow-task-release 생성 전에는
전체 검사가 실패한다. 로컬 검사는 참조와 키 요구사항만 확인한다. 운영 리소스의 존재나 값은 판정하지 않는다.

설정 배포는 제안 SHA, 이미지 전용 배포와 복구는 기존 main SHA의 Argo 매니페스트를 확인한다.
서비스 잠금 안에서 GitOps migration/ownership/sources.yaml의 ConfigMap 소유 범위와 엔코아
config/contracts.yaml의 Secret 키 계약을 사용한다. 변경 앱 밖의 ConfigMap 의존성도 조회한다.
Pod, initContainer, envFrom, 환경변수, 볼륨, projected, subPath, 이미지 인증과 내장 Job·Pod를 검사한다.
스크립트에서 동적으로 만드는 경로와 비밀값 자체의 유효성은 확인하지 않는다.

원격 kubectl은 default에서 참조된 객체별 get을 실행하고 이름 목록만 SSH로 반환한다.
Kubernetes에서 Secret get 권한은 값에도 접근할 수 있으므로 권한을 자동 추가하지 않는다.
필수 객체나 키 누락, 권한 오류, 미등록 참조는 쓰기를 차단한다. 선택 참조 누락은 경고로 남긴다.
복구 검사 실패 시 잠금은 유지되며 deployment.jsonl의 reference-blocked와 manual-recovery를 확인한다.

### 재생기와 일 배치의 GitOps 사전 검사

Jenkins CD는 GitOps 반영과 복구 직전에 대상별로 다음 실행용 Job 템플릿을 검사한다.
이 검사는 Job을 시작하지 않는다. 실행 중인 작업에 대한 기존 잠금·대기 조건은 그대로 적용한다.

**유휴 상태의 이미지 갱신**. 승인된 replay 또는 day-close의 단일 이미지 변경과 그 복구에서만
다음 실행 ID와 CD_JOB_EVIDENCE를 요구하지 않는다. 잠금을 잡은 뒤 기존 정책으로 재생 시계가
no_replay이고 처리 품질이 정상인지 확인한다. 실행 중인 Job, 일 배치 DAG, 학습과 재개 잠금도
해당 서비스 정책에 따라 확인한다. 진행 중이면 대기하고 관측이 불완전하면 차단한다.
템플릿 구조, digest, 정적 참조, PVC, Kafka 주소와 구형 일 배치 코드 검사도 유지한다.
이 경우 감사 기록에 idle-templates가 남는다. 같은 배포에 포함된 Redis·스트리밍 등 다른 대상의
실행 ID 검사는 면제하지 않는다.

**실제 실행**. 일반 재생은 [실행 절차](../../../docs/kubernetes/release.md)에 따라 입력과 실제 설정을
다시 검사한다. 일 배치는 신규 Job 생성 전 실행 설정과 게시 방식별 Secret 키를 검사한다.
템플릿 갱신 성공만으로 재생이나 일 배치 실행을 승인하지 않는다.

**Redis 컨슈머 이미지 교체**. 별도 재생 ID를 쓸 때 실행 표식이 있으면 표식과 Airflow의 실행 ID를 확인한다.
표식이 없고 `redis-consumer-run`에도 `TEAM5_REPLAY_LINK`가 없는 경우에만 기존 실행 증빙으로 이미지 변경을 검토한다.
Spark·Delta 정지, 정상 파드 3개, 승인 ID, 설정 키 6개의 참조와 실행값, Kafka 그룹·토픽·파티션 소유권과 처리 위치를 확인한다.
동기화로 표식을 추가하거나 제거할 수 없다. 기존 Job 잠금 및 처리 위치 역행 방지는 그대로 적용한다.
이 검사는 재생 시작이나 일 마감 실행을 승인하지 않는다.

**최초 전환 및 실행 증빙을 요구하는 검사**. 아래 조건은 유휴 이미지 변경으로 대체할 수 없다.

- `CD_REPLAY_RUN_ID`를 생략하면 `CD_STREAM_RUN_ID`를 사용한다. 별도의 ID를 지정할 때는 GitOps 모드에서
  spark-decision과 delta-loader의 최신 세대가 관측되고 두 Deployment 모두 복제본과 종료 중인 파드 수가 0이어야 한다.
  Redis 파드 템플릿의 `team5.io/replay-run`과 Airflow의 `REPLAY_RUN_ID`가 승인 ID와 일치해야 한다.
  이때 Redis 실행 설정 6개는 redis-consumer-run의 필수 키를 참조한다. 표식이 없는 기존 공용 실행에서는
  redis-consumer-run과 nov-full-20261212-run의 실행 ID·행동 토픽·정제 토픽·속도를 대조한다.
  이미지 전용 유휴 템플릿 변경은 기존 검사를 유지한다. 실행 ID 지정만으로 Job을 시작하지 않는다.
  두 토픽은 서로 달라야 하며 기본 보존 시간
  10,800초에서 재생 속도는 0 초과 18 미만이다. airflow-training의 REPLAY_RUN_ID와
  delta-state PVC의 Bound 상태도 확인한다.
- CD_JOB_EVIDENCE는 CD 관리자가 확인한 공개 항목만 담은 JSON 객체다. 공통 replay_run_id에
  승인한 ID를 넣는다. 재생기는 실제로 확인한 workload_path가 releases/<실행 ID>/workload.parquet와
  같아야 한다. pipeline-config의 Kafka 주소와 redis-consumer의 주소 집합이 일치해야 한다.
  직접 지정한 주소 또는 같은 pipeline-config의 필수 키 참조만 사용한다. 실행 설정 네 항목은
  대조를 마친 두 재생 ConfigMap 중 하나를 참조해야 한다. 읽기 전용 마운트도 확인한다.
- CD_JOB_EVIDENCE의 spark_publisher는 승인한 최종 명령에 --automatic, --online,
  --spark-publisher가 모두 있을 때만 JSON true로 지정한다. 이때 publish가 사용하지 않는
  fallback-publisher의 AWS 키 두 개만 생략한다. 누락 또는 false이면 두 키 모두 필수다.
  문자열과 숫자는 거부한다. Redis의 REDIS_URL과 delta-rustfs-credentials의 rustfs-spark.jceks는
  양쪽 모두 필요하다. 증빙은 게시 방식을 변경하지 않으며 Secret 부재로 모드를 추정하지 않는다.
- 일 배치는 실제 제어 서버의 최종 명령에 --release-template이 한 번 있는 경우에만
  release_template을 JSON 불리언 true로 기록한다. online_redis_secret에는 해당 실행 계획의
  Redis Secret 이름만 넣는다. CD는 REDIS_URL 등 필요한 키 이름만 확인한다. 기존 v 태그로
  복구하면 day-batch-redis-14e677942425의 실행 코드 6개도 필요하다. 새 SHA 이미지는
  실행기의 SHA-256 검사와 함께 사용한다.
- 증빙에 비밀값을 넣지 않는다. 도구는 PVC 내부 파일과 제어 서버 명령을 직접 읽지 않는다.
  실행 계획이나 입력이 바뀌면 증빙을 갱신한다. 증빙 변경은 GitOps 대기 후보 설정 해시에
  반영되어 재승인을 요구한다. 누락·불일치·조회 실패 시 쓰기 전에 차단한다.

### GitOps 배포 전 검사 실패와 다음 후보

이미지·DAG 후보가 applying에 들어간 뒤 잠금 안에서 필수 참조나 기존 상태 검사가 실패하면
해당 빌드는 실패한다. GitOps 쓰기 및 학습 잠금 시도가 없고 워커 수신 재개와 배포 잠금 해제까지
확인한 경우에만 현재 티켓과 PVC의 후보를 다시 대조한다. 일치하면 저장된 승인을 폐기하고
후보와 대상 목록을 review로 보존한다. deployment.jsonl에 preflight-failed가 남는다.

- 예약 검사는 이 후보를 그대로 재배포하지 않는다. 원인을 해결하고 새 CI 후보를 등록하면 새 승인을 받는다.
  필요한 대상이 빠졌다면 기존 대상과 새 대상을 합쳐 CI에 재검사를 요청한다.
- 정상적인 작업 대기와 Airflow의 명시적인 BUSY 응답은 기존 waiting 및 예약 재검사를 유지한다.
- 자동 GitOps 배포에서 변경 전 Argo CD 상태 조회나 SSH 검사 허용 여부 조회가 연결 오류 또는 시간 초과로 실패하면 단일 서비스도 예약 실행에서 다시 확인한다. 승인 유효 시간과 후보·계획 일치 검사는 그대로 적용한다.
- SSH 명령 거부나 원격 명령 오류, 배포 가능한 서비스가 하나도 없는 일괄 사전 검사 차단은 review로 보관하고 기존 승인을 폐기한다. 변경이 시작됐거나 잠금 해제가 불확실한 작업에는 이 자동 재시도를 적용하지 않는다.
- Jenkins 실행 번호가 생겨도 에이전트가 Pending이면 승인 요청과 재검사가 진행되지 않는다. 이때 ci-cd 네임스페이스에서 파드의 스케줄링 이벤트와 성공 기록 볼륨의 고정 노드를 확인한다. 예약 가능한 메모리는 해당 노드의 allocatable에서 기존 requests를 뺀 값으로 확인한다.
- GitOps 쓰기나 학습 잠금 결과가 불확실하거나 워커 정리·잠금 해제에 실패하면 applying을 자동 해제하지 않는다.
  실행이 중단되어 이미 남아 있는 applying 기록도 자동으로 변경하지 않는다.
  이 경우 GitOps main 이력, Argo CD 동기화 결과, 워커와 잠금 상태를 대조한 뒤 복구 여부를 판단한다.

### 전환 전 로컬 검사

개발 저장소 루트에서 PyYAML이 있는 Python으로 `python -B infra/srcs/kubernetes/ci-cd/dispatcher/preflight.py`를 실행한다.
제어 파일 4개의 경로와 LF 기준 내용을 묶어 SHA-256을 출력한다. 운영 근거가 없으면 종료 코드 2다.
해시는 검토 자료이며 승인값을 자동 입력하지 않는다. GitOps 검증 단계에서도 앱 목록과 정책 범위를 대조한다.

`--evidence <로컬 JSON>`은 별도로 확인한 정보만 대조한다. 토큰과 자격 증명 원문은 넣지 않는다.
최상위 ci, cd 객체에 각 잡의 환경변수 이름과 문자열 값, credentials에 자격 증명 ID 배열을 기록한다.
`--config`를 추가하면 config 객체로 설정 승인 잡도 확인한다. 필요한 ID와 플래그 목록은
[사전 검사](dispatcher/preflight.py)의 CREDENTIALS와 FLAGS가 기준이다. 알림을 켤 때는 웹훅 ID도 확인한다.
cd와 config 각각에서 CD_ARGOCD_REVIEWED_SHA256, CD_DISCORD_GUILD_ID, CD_DISCORD_CHANNEL_ID,
CD_DISCORD_PRIMARY_APPROVER_ID, CD_DISCORD_APPROVER_IDS를 확인한다. 조성현·이여찬 계정과 대조한 경우에만
approvers_verified를 참으로 표시한다. 두 잡의 서버·채널·승인자 집합이 같아야 한다.
일반 CD 잡은 현재 Jenkinsfile이 요구하는 배포 프로필 값도 대조한다.
ci_pvc, cd_pvc, argo_sources, source_guard, restricted_ssh, recovery_rbac는 각각 성공 기록 재조회,
앱 원본, 정책 적용, SSH 명령 제한, 복구 최소 권한을 점검해 최상위 불리언으로 기록한다.
누락·불일치는 1, 입력 대조 성공은 0이다. 이 도구는 Jenkins나 클러스터를 조회하지 않는다.
[병합 순서와 삭제 보류 사유](GITOPS-CUTOVER.md)를 함께 확인한다.

## 실시간 판정 인계와 결제 스키마

- Consumer 이미지에서 보존 구간 인계 모의 검사를 실행한다. 최초 인계는 GitOps apps/live-decision/README.md의 동결 절차를 따른다. 기존 판정기 정지와 경계 증빙 없이 자동 기동하지 않는다.
- 웹 이미지의 store 마이그레이션 0010과 check_payment_schema 명령을 검사한다. CI와 CD 검사는 테이블을 생성하지 않는다. 교체 전에 승인된 새 이미지로 Django 쓰기 DB에서 showmigrations store와 migrate store 0010_test_payment_order --plan을 확인한다. 0009까지 적용됐고 계획이 해당 전진 작업 하나일 때만 별도 승인 후 한 번 적용한다. 최신 DB에 이전 번호로 migrate하지 않는다.
- 마이그레이션 검증이 필요하면 같은 쓰기 연결에서 check_payment_schema를 별도로 실행해 이력, 테이블, 읽기·삽입·갱신 권한과 열을 확인한다. CD는 이 명령을 호출하지 않는다. 앱 복구 시 테이블을 보존한다.
- 실제 전환 전 SSH 제한기에서 사용하는 service_probe.py 및 live_probe.py 신뢰본과 검토 해시를 대조한다. 증빙이 없으면 배포하지 않는다.
