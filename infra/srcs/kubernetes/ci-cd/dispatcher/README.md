# 변경 파일로 CI와 배포 후보 구분하기

## #313 데이터 커밋별 검사

신뢰된 `origin/dev`의 일반 CI에서는 게시 여부와 변경 경로에 관계없이
[데이터 팀 검사기](../../../../../data-pipeline/docs/ci-313/README.md)를 공통 검사 전에 호출한다.
기존 변경 감지, 오프라인 검사와 Spark·Redis 이미지 시험은 그대로 수행한다.

- Git 전체 이력이 필요하다. 최초 기준은 `CI_DATA_INITIAL_BASE`에 지정한 검토된 조상 SHA 40자리다.
  지정하지 않으면 Jenkins가 제공한 직전 성공 SHA(`CI_BASE`)를 최초 기준으로 사용한다.
  둘 다 없거나 이력이 얕거나 기준을 찾지 못하면 차단한다. 기준 커밋 자체를 제외하고 HEAD까지 검사하며
  일반 재실행에서 마지막 `data-tested.json`의 HEAD가 같고 `passed=true`일 때만 그 성공 기록을 재사용한다.
  최초 기준만 있거나 직전 검사 실패, 새 SHA, `FULL_REBUILD=true`이면 실제 검사를 실행한다.
  재사용할 때도 체크아웃·이력·실행기와 저장 직전의 체크포인트를 확인한다.
  `result.json`에는 `mode=reuse`, `commits=[]`와 직전 빌드 `reused_from`, 실제 검사 빌드 `tested_build`를 기록한다.
  이 경우 SHA별 원본 로그는 `tested_build`의 보관 파일에서 확인한다.
- 최초 연결 전에는 담당자와 검사 범위를 정한다. 병합으로 들어오는 과거 브랜치까지 검사하므로
  `data_checks.py`가 없는 커밋이 섞이면 패키지 설치 전에 해당 SHA를 출력하고 전체를 차단한다.
  단, #572로 들어온 `c02c0583`, `29dee5b5`, `3240e9f6`은 전체 SHA를 대조하고
  부모가 하나이며 부모와 해당 커밋 모두 실행기가 없고 변경 경로가 전부 `infra/`인 경우만 제외한다.
  현재 HEAD와 병합 커밋은 반드시 검사한다. 제외 내역은 `result.json`의 `excluded_legacy_infra`에
  남기며 통과한 시험으로 집계하지 않는다. 이 예외 때문에 최초 기준이나 저장된 검사 위치를 옮기지 않는다.
- Jenkins는 실제 검사 빌드의 `.ci-results/data-commits/` 아래에 SHA별 로그, `result.json`과
  검증이 끝난 경우 `checked.json`을 보관한다. 검사기는 임시 소스에서 실행하며 배포 자격 증명을 전달하지 않는다.
- 계획 Pod는 CI PVC를 읽기 전용으로 사용한다. 보관에 성공한 뒤 기존 쓰기 전용 단계에서
  `team5-ci-success`의 `data-tested.json`을 원자적으로 교체한다. 게시·배포 기록인 `success.json`과 분리한다.
  검사 기록에 실패하면 빌드로 넘어가지 않는다. 쓰기 단계 전의 오류는 다음 실행에서 다시 검사한다.
- 과거 실행기가 unittest 실패 요약 뒤에 남긴 `Incomplete data pipeline tests: offline` 한 줄은 허용한다.
  실패로 기록하며, 요약이 없거나 다른 출력이 이어지면 검사 기록을 갱신하지 않는다.
- 중간 커밋이 실패하면 기록을 남기고 전체 묶음의 이미지 빌드·게시·배포 후보 생성을 막는다.
  마지막 커밋에서 이미 복구했다면 같은 HEAD로 일반 CI를 다시 실행해 별도로 통과해야 한다.
  이력·명령·로그 오류나 누락된 결과에는 검사 지점을 옮기지 않는다.

[CI 종료 알림 설정과 확인 방법](../../../../docs/kubernetes/ci-notice.md)

저장소 루트에서 Python 가상환경을 활성화하고 실행한다. 로컬 검사에는 Git과
`kubectl kustomize`를 지원하는 클라이언트가 필요하다. 클러스터 접속 정보는 필요하지 않다.

```sh
kubectl version --client
python -m pip install -r infra/srcs/kubernetes/ci-cd/dispatcher/requirements.txt
python infra/srcs/kubernetes/ci-cd/dispatcher/detect_changes.py --base 7d2b841 --head ee6accd
python -m unittest discover -s infra/srcs/kubernetes/ci-cd/dispatcher/tests -v
```

예시는 웹 이미지 한 개와 프론트·장바구니 워커 두 배포 후보를 출력한다.
스크립트는 로컬 Git 커밋 두 개의 최종 차이로 JSON 계획만 출력한다.
Jenkins 호출, 이미지 게시, 승인, Argo CD 동기화는 실행하지 않는다.

- `--base`는 직전 CI 성공 커밋, `--head`는 이번에 검사할 커밋이다. 호출자가 SHA를 보관한다. 실패 시 기준을 전진시키지 않는다. 두 커밋 모두 로컬에 있어야 한다.
- `ci.checks`는 검사 이름, `ci.builds`는 파이프라인별 이미지 이름, `ci.validate_manifests`는 배포 파일 검사 대상이다. 이름은 논리적 분류이며 실제 Jenkins 잡의 존재를 보장하지 않는다.
- `cd_candidates.images`는 이미지별 사용처, `cd_candidates.manifests`는 설정 변경 후보이다. 승인 여부와 운영 배포 시점은 별도로 결정한다. 진행 중인 재생이나 학습 작업을 자동으로 다시 시작하지 않는다.
- 첫 실행에서 기준을 생략하거나 `unmapped` 경로가 있으면 전체 이미지 검사를 계획하고 `review_required`를 켜며 배포 후보를 비운다. 잘못된 커밋은 종료 코드 2로 실패한다.
- Git 밖에서 바뀐 ConfigMap, Secret, Argo CD 패치, 실제 파드 이미지는 감지할 수 없다. 배포 직전 별도로 대조해야 한다. 비밀 값은 이 파일이나 JSON에 넣지 않는다.

### 모니터링·Discord 알림 변경과 서비스 이미지 배포

GitOps 모드에서 Jenkins는 `services.yaml`의 `gitops_separate_review`에 등록된 파일을
`.ci-results/plan.json`에 그룹별로 기록한다. 이 목록은 별도 검토용이며 `candidate.json`에는 전달하지 않는다.

- 웹 코드와 알림 설정을 함께 바꾸면 두 변경을 검사한다. 검사에 통과하면 웹 이미지만 기존 게시·승인·잠금 절차를 따른다.
- 이 설정만 바꾸고 별도로 재개할 작업이나 전체 빌드 요청이 없으면 이미지 빌드와 배포 후보 생성은 생략한다.
- Grafana·Prometheus·Discord 알림 구성은 로컬에서 렌더링한다. 알림 카드 공용 파일은 Prometheus와 알림 서비스 양쪽을 검사한다. 단독 YAML은 구문을 검사하고 알림 프로그램은 실행하지 않는다.
- 새 파일은 정확한 경로를 검토 후 등록한다. 등록 파일이 사라지거나 렌더링이 실패하면 빌드 전에 멈춘다. 미등록 설정, 기존 대기 후보, Argo CD 설정과 Airflow DAG의 보호 절차는 유지한다.
- `prometheus/redis_lag.py`는 Redis 컨슈머 이미지 입력으로 계속 빌드한다. Jenkins의 Discord 배포 승인·거절 로직은 기존 절차를 따른다.

[서비스별 이미지 빌드](../build/README.md)에서 같은 변경 감지 규칙을 사용한다.
공통 데이터 처리 코드 변경은 Redis 컨슈머·Spark·일 배치로 전파된다.
탐색 집계기와 Redis 소비 지연 코드는 컨슈머 이미지에만 추가한다.

## Spark Operator 이미지 검토

[검사 도구](operator_ci.py)는 공통 spark-stream 빌드, Operator 설정 또는 전용 테스트, Spark Argo CD 앱 변경 시 [Operator 검사](../../../../test/spark_operator_test.py)를 실행한다. 명세만 바뀌면 이미지를 다시 빌드하지 않는다. [로컬 검증 절차](../../spark-operator/README.md)에 따라 SPARK_HELM_RENDER와 ARGO_APPLICATION_CRD를 제공하면 스키마까지 검사한다. 두 입력이 준비되지 않으면 스키마 검사는 건너뛴다.

1. 계획 단계에서 행동 판정과 Delta의 이름, 단계, 실행 파일, 이미지 고정, 개별 이미지 재정의 여부와 정지 상태를 검사한다. 공통 이미지 빌드 대상이면 기존 이미지와 원본 명세 해시를 보관한다.
2. 신규 빌드는 네트워크를 차단한 상태에서 두 단계와 필수 옵션을 검사하고 게시 후 `spark.digest`를 읽는다. 같은 커밋의 게시 이미지를 재사용할 때는 `plan.json`의 `reused.spark`에서 `spark-stream` 이미지 주소를 검증해 digest를 얻는다. 이때 `spark.digest`를 새로 만들지 않는다. 두 기록이 동시에 존재하거나 필요한 기록이 없으면 수집을 중단한다. 어느 경우든 검증한 커밋·태그·digest가 `candidate.json`과 일치해야 한다.
3. Jenkins가 `.ci-results/spark-operator-release.json`을 별도 보관한다. spark-decision과 spark-delta의 검토용 변경안은 이름, 정지 상태와 기존 이미지를 확인한 뒤 /spec/image만 교체하도록 구성한다. 11월 전용 spark-decision 이미지는 사용하지 않는다.

이 산출물은 CD 잡에 전달하지 않는다. 기존 Deployment의 배포 정책과 SparkApplication의 suspend 설정은 유지한다. 자동 전환과 복구는 별도 작업이다.

## 피드백 적재 서비스 (#343)

`feedback-bronze-1216`의 `feedback` 컨테이너는 Spark와 Delta가 쓰는 `spark-stream` 이미지를 공유한다.
[선택 규칙](services.yaml)은 빌드할 커밋에 `infra/srcs/kubernetes/feedback/deployment.yaml`이 포함됐는지 확인한다.
로컬의 미추적 파일과 다른 워크트리의 파일은 판단에 사용하지 않는다.

| Git 커밋의 상태 | 검사 및 배포 후보 |
| --- | --- |
| 배포 파일이 없음 | 기존 `spark`, `delta`만 이미지 후보에 포함 |
| 피드백 YAML만 추가·수정 | Spark 검사와 Deployment·컨테이너·이미지 검증, 피드백 매니페스트만 후보로 기록 |
| 배포 파일이 있고 Spark 이미지를 빌드 | 일반·전체 빌드 모두 같은 digest의 사용처에 `feedback-bronze-1216` 추가 |

CI는 입력 데이터를 적재하지 않는다. [CD 계획](../argocd/release.py)에 피드백 Deployment와 컨테이너 이미지 패치가 포함된다.
피드백 이미지는 [스트리밍 배포 보호](../README.md#스트리밍-배포-보호)를 활성화한 경우에만 교체한다. 기존 피드백 실행 ID, 체크포인트와 쿼리 ID를 유지한다.

## 학습 워커와 일 배치 제어, Airflow 본체

| 변경 예시 | 새로 빌드할 이미지 |
| --- | --- |
| 추천 순위 학습, 구매 전환 학습, 학습 전용 의존성 | `ml-train` |
| 추천 추론 `inference.py`, 홈 추천 탐색 `exploration.py`, 순위 판정 `serving_selection.py` | `ml-train`, `api` |
| `mlops/retraining_dag.py`, `ml/retraining/airflow_tasks.py` | `ml-train`, `airflow-control` |
| `mlops/replay_daily.py`, `Dockerfile.task` | `airflow-task` |
| `mlops/replay_clock.py` | `airflow-task`, `ml-train` |
| 공통 Airflow 런타임, `ml/retraining/steps.py`, `ml/retraining/targets.json` | `airflow-task`, `ml-train`, `airflow-control` |
| `Dockerfile.control` 또는 그 전용 `.dockerignore` | `airflow-control` |
| `airflow/dags/`의 ConfigMap 원본 | 이미지 빌드 없이 배포 설정 검사 |

학습 이미지의 `COPY mlops/*.py`에 맞춰 `mlops` 바로 아래에 새 Python 모듈을 추가해도 `ml-train`을 선택한다.
빌드에서 제외한 `mlops/replay_daily.py`는 `airflow-task`만 빌드하고 `mlops/test_*.py`는 검사만 한다.

추천·구매 전환 코드가 바뀌면 백엔드 호환성 검사도 실행한다. 학습 전용 변경의 이미지 배포 후보는
`airflow-worker-release` 하나다. 본체는 DAG를 읽을 때 학습 워커의 생성 경로만 저장한다.
워커가 태스크에서 처음으로 학습 기능을 호출할 때 실제 구현을 불러온다.
[이미지별 DAG 검사](check_dags.py)는 로컬 DAG를 읽기 전용으로 연결해 본체의 Kubernetes 실행 설정과
워커의 두 모델 학습 호출을 확인한다. 실제 학습과 모델 게시는 실행하지 않는다.

## 일 배치 제어 이미지

`replay_automation.close_day`는 `airflow-task`로 날짜 경계를 확인하고 일 배치 요청, 품질 결과 확인, 재생 재개를 처리한다.
실제 배치 Job은 `daily-batch`로 실행한다. 모델별 입력 검사가 필요한 `trigger_training`과 재학습 태스크는 기존 `ml-train`을 쓴다.

1. CI가 `airflow-task`를 검사하고 게시하면 [결과 수집기](ci.py)가 커밋과 게시 digest를 대조해
   `.ci-results/airflow-task-release.json`을 만든다. 이 파일은 `default` 네임스페이스의 `airflow-task-release` ConfigMap이다.
   [파드 템플릿](../../airflow/task/pod-template.yaml)은 이미지 자리표시자가 포함된 입력이므로 직접 적용하지 않는다.
2. 최초 전환 시 실행 중인 작업이 끝난 뒤 ConfigMap을 먼저 준비한다. 스케줄러에 볼륨을 연결하고
   `/opt/airflow/executor/daily-task.yaml`의 이미지가 배포 후보의 digest와 일치하는지 확인한 뒤 새 DAG를 활성화한다.
   일 배치 템플릿이 없으면 스케줄러는 기동할 수 있으나 `close_day`를 실행할 수 없다.
3. 템플릿만 바뀌면 배포 설정 후보만 기록한다. 이때는 기존에 검증한 이미지 digest로 템플릿을 다시 만들어야 한다.
   이미지가 없는 후보는 CD 계획에 `needs-task-image`로 남는다. 새 이미지가 있으면 CD가 같은 커밋의 템플릿과 digest로 ConfigMap을 동기화한다.

## 통합 Jenkins CI

[통합 Jenkinsfile](Jenkinsfile)은 한 번 체크아웃한 커밋의 Git 아카이브를 각 에이전트에 전달한다. 실행 중 다른 커밋이 들어와도 테스트와 빌드에는 같은 소스가 사용된다. Jenkins에서 실행할 때는 전체 Git 이력이 필요하다.

공통 검사 단계는 [checks.py](checks.py)에 `--install-kubectl`을 전달한다. 검사 대상 또는
검증할 매니페스트가 있으면 Python 컨테이너의 `curl`로 Kubernetes 공식 배포 경로에서
Linux용 `kubectl v1.36.1`을 받는다. 에이전트에서 `dl.k8s.io`와 HTTPS 리디렉션 대상에
접속할 수 있어야 한다. 버전을 바꿀 때는 amd64와 arm64 각각의 공식 SHA-256도 함께 갱신한다.

임시 폴더에 받은 파일의 해시를 검증한 뒤 실행 권한을 주고, 공통 검사에서만 해당 경로를
우선 사용한다. 경로와 `kubectl version --client` 결과를 로그에 남긴다. 다운로드나 검증에
실패하면 빌드 전에 중단한다. 로컬에서 설치 옵션을 생략하면 기존 PATH에서 클라이언트를 찾는다.

Argo CD 설정 검토용 Jenkinsfile과 컨테이너 정책 파일은 `argocd` 검사로 분류한다.
스트리밍 복구 시험용 `stream-release/compose.yaml`과 `verify_resume.py`는
`data-pipeline` 검사로 분류한다. 이 네 파일만 변경되면 이미지 빌드나 배포 후보를 생성하지 않는다.
CI에서 스트리밍 시험 환경을 기동하지 않는다. 미분류 경로가 있으면 기존대로 게시를 차단한다.

1. `GIT_PREVIOUS_SUCCESSFUL_COMMIT`부터 `GIT_COMMIT`까지 비교해 `.ci-results/plan.json`을 보관한다. 실패한 커밋 이후에 다른 변경이 들어와도 직전 성공 이후의 전체 차이를 검사한다.
2. 공통 구문·배포 설정·커밋별 데이터 검사가 실패하면 전체를 중단한다. 선택된 서비스의 소스 검사 실패는 해당 서비스의 빌드와 재사용을 막는다. 변경 경로가 없는 일반 실행은 기존 대기 대상만 처리한다.
3. 한 실행의 모든 그룹을 같은 임시 Docker 데몬에서 순차 빌드한다. 그룹마다 소스 디렉터리를 분리하고 이미지 ID를 저장한다. [실행 검사](smoke.sh)는 네트워크를 차단한 컨테이너에서 실제 이미지 ID와 전체 Git 커밋 라벨을 확인한다. 브라우저와 HTTP 검사는 기존 격리 시험 환경을 사용한다.
4. 각 서비스 검사 직후 [게시 스크립트](publish.sh)의 `--check-only`로 ID와 커밋 라벨을 재확인한다. 통과한 이미지에만 게시 자격을 연결하고 Docker Hub에서 다시 받은 ID와 digest를 검증한다.
5. [결과 수집기](ci.py)는 실패·보류 목록을 반영하고 나머지 대상의 영수증이 정확히 일치해야 후보를 생성한다. CI 성공 기록에는 그 대상만 남는다. CD 요청은 마지막에 한 번만 보낸다. 실패한 서비스가 있으면 Jenkins 빌드 결과는 FAILURE다. 공통 검사 실패, 빈 후보, 게시 비활성화, 수동 전체 검사에는 CD를 요청하지 않는다.

| 대상 | 주요 확인 항목 |
| --- | --- |
| frontend | Django 상품·오류와 PostgreSQL 조회, 이미지 빌드 시 Node 테스트와 브라우저 시나리오 |
| backend | 추천·구매 전환·쿠폰, 임시 PostgreSQL, 빌드 이미지 HTTP 응답 |
| conversion-worker | 워커 소스 또는 Dockerfile.worker 변경 시 재할당·종료 대기·실패 토픽·커밋 시험 후 전용 이미지 빌드. 워커 테스트만 바뀌면 시험만 수행 |
| ml | 추천·전환 모델, 재학습 요청과 DAG 구성, 두 모델의 학습 태스크 호출 검사 |
| redis-consumer | 소비 지연 모의 테스트, Redis·재생기 의존성, Parquet 읽기·쓰기 |
| spark | 체크포인트·경로·메모리, 피드백 저장소 및 적재 명령, 로컬 Delta 쓰기와 재조회 |
| spark-decision | 11월 재현 이미지의 패치 체크섬, 판정 모듈 로드 |
| day-close | 품질 집계, Soda·Delta와 마감 실행기 로드 |
| airflow | 재학습 요청과 DAG 구성, KubernetesExecutor, 학습 소스 제외 확인 |
| airflow-task | 모의 Redis로 일 배치·재개 검사, 전용 파드 선택, 재학습 시각 판정, 학습 코드 제외 확인 |
| mlflow | MLflow·PostgreSQL 드라이버·객체 저장소 클라이언트 로드 |

공통 검사 중 Docker CLI나 kubectl이 필요한 단위 테스트는 해당 도구가 설치된 환경에서만 실행된다. Ansible·Terraform 등의 변경에는 파일 구문과 공통 검사만 적용한다. 서버 연결과 실제 인프라 변경은 수행하지 않는다.

### API와 학습 모델 호환성

통합 잡은 `backend` 또는 `ml`을 빌드하거나 재사용할 때 [호환성 검사](../backend/check-model-compatibility.sh)를 실행한다. 두 신규 이미지 조합이 실패하면 각 이미지를 GitOps의 고정된 상대 이미지와 다시 검사한다. 이때 한쪽만 통과하면 그쪽만 승인 대상으로 남긴다. 둘 다 개별 통과하면 동시 교체가 불가능하므로 둘 다 보류한다. 소스·빌드·게시 단계에서 한쪽만 실패한 경우에도 나머지 한쪽과 기존 상대 이미지의 재검증이 필요하다. GitOps 기준이 없으면 분리하지 않는다.
비교할 두 이미지 주소는 `.ci-results/plan.json`의 `model_pair`에 남는다.

| 빌드 대상 | 검사할 API | 검사할 학습 이미지 |
| --- | --- | --- |
| backend, ml | 새 API | 새 학습 이미지 |
| backend | 새 API | [학습 워커 설정](../../airflow/worker-release.yaml)의 `image` |
| ml | [백엔드 배포 설정](../../backend/deployment.yaml)의 `fastapi` | 새 학습 이미지 |

두 이미지가 모두 바뀌면 같은 에이전트에서 차례로 빌드하고 호환성 검사를 통과해야 둘 중 첫 번째 이미지 게시를 시작한다.
한쪽만 바뀌면 같은 Git 커밋의 배포 설정에서 상대 이미지의 digest를 읽고 [읽기 전용 계정으로 가져온다](pull-model-base.sh).
비교용 이미지는 다시 빌드하거나 배포 후보에 넣지 않는다. Git과 실제 배포 버전이 다르면 결과는 Git에 기록된 조합에만 해당한다.

1. 학습 이미지가 [합성 데이터로 작은 모델 두 개를 학습](../backend/make_model_case.py)하고 추천 순위 판정 파일과 보정된 구매 전환 모델을 만든다.
2. API 이미지가 [실제 모델 로더](../backend/verify_model_case.py)로 묶음을 읽는다. 추천 입력 버전·순위 판정 해시·점수, 구매 전환 피처·보정 확률·쿠폰 판정을 대조한다.
3. 통합 잡은 `--http`로 [모델 HTTP 검사](../backend/check-model-http.sh)를 실행한다. 두 세대의 합성 모델을 사용하며, 이미지 조회·모델 생성·결과 비교 중 하나라도 실패하면 해당 이미지 게시와 배포 후보 생성을 중단한다.

[HTTP 검사 코드](../backend/check-model-http.py)는 API 이미지의 기본 기동 명령을 사용하고 워커 수를 1로 고정한다.
임시 PostgreSQL 18과 Redis 8.2, API가 외부 통신이 차단된 네트워크의 루프백만 공유한다.
PostgreSQL에는 실제 구매 전환 테이블과 [시험용 상품·관계 데이터](../backend/model-http.sql)를 넣는다.
S3 객체 조회는 로컬 HTTP 서버로 재현하며 API의 모델 로더와 해시 검사를 그대로 거친다.

| 순서 | 통과 기준 |
| --- | --- |
| 첫 모델 로드 | 두 버전 조회 API의 모델 버전과 SHA-256이 합성 모델과 일치한다. 홈 추천이 HTTP 200, `is_fallback=false`로 상품 2·3·4를 반환한다. |
| 잘못된 순위 판정 파일 게시 | 외부 체크섬은 유효하지만 모델 해시가 다른 파일을 거부한 로그가 남는다. 재조회 후에도 기존 버전과 추천 순서가 유지된다. |
| 정상 모델 교체 | 같은 API 프로세스에서 두 모델의 새 버전과 SHA-256을 읽는다. 같은 요청에 상품 3·4·5가 나온다. |
| 구매 전환 | 각 버전의 시험 요청 4건에서 보정 확률과 쿠폰 대상 여부를 대조한다. 예측 ID·버전·묶음 해시·확률이 PostgreSQL에 저장된 값과 일치한다. `source=test`라 Kafka로 발행하지 않는다. |

상품 번호는 시험용 카탈로그에만 적용한다. 모델 저장소가 없을 때의 [대체 추천·인증 검사](../backend/check-image-http.py)는 기존 API 빌드에서 별도로 실행한다.

로컬에 API와 학습 이미지가 있으면 저장소 루트에서 아래와 같이 실행한다. 예시 태그를 각 로컬 이미지 이름으로 바꾼다.
PostgreSQL과 Redis는 스크립트에 고정된 digest가 없으면 Docker가 해당 공개 이미지를 내려받는다.
`--http`를 생략하면 첫 모델의 로더와 예측 결과만 빠르게 비교한다.

```sh
sh infra/srcs/kubernetes/ci-cd/backend/check-model-compatibility.sh local-api:ci local-ml:ci --http
```

### 서비스별 검사와 게시 경계

- 여러 그룹은 [배치 에이전트](batch-agent.yaml) 하나에서 실행한다. 단일 그룹은 기존 전용 에이전트를 유지한다.
  Docker 데이터는 [전용 로컬 PV·PVC](build-storage.yaml)에 유지하며 이미지 tar를 Jenkins 컨트롤러로 전송하지 않는다.
- 전환 전에 k8s-04의 별도 60GB 디스크를 /mnt/jenkins-build에 영구 마운트한다. 재부팅 후에도 별도 장치의 UUID와 마운트가 일치하고 포맷 후 가용 공간이 50Gi 이상인지 확인한다.
  마운트를 확인한 뒤에만 디스크 안에 docker-data 디렉터리와 빈 파일 docker-data/.team5-jenkins-build를 준비한다. 루트 파일시스템에 대체 경로를 만들지 않는다.
- 관리자가 ci-cd 네임스페이스의 team5-jenkins-build PVC와 동명 PV가 Bound인지 확인한 뒤 에이전트를 전환한다.
  PVC가 없으면 파드가 시작되지 않으며, 표식 파일이 없으면 Docker 시작을 거부한다. PV 노드 제약으로 k8s-04에만 배치된다.
- 50Gi는 바인딩 기준이며 파일시스템 사용 상한이 아니다. Docker 컨테이너의 임시 저장소 요청 12Gi와 제한 36Gi는 그대로 두며 PVC 사용량과 별도로 관리한다.
  Retain 정책으로 캐시가 남는다. ReadWriteOnce는 같은 노드의 복수 파드를 허용하므로 team5-ci 전용으로 사용하고 기존 파드 종료 전에는 다른 데몬이 열지 않도록 한다.
  Docker 데이터는 성공 기록으로 사용하지 않고 매 실행마다 이미지 ID를 검증한다.
- [일괄 빌드 공간 검사](build-space.sh)는 표식 파일, /docker-data 하위 경로의 마운트, 50Gi 이상인 파일시스템과 로컬 Docker 루트를 확인한다.
  에이전트의 Unix 소켓만 사용하며 원격 Docker 및 빌더 환경변수를 해제한다. 확인 실패 시 캐시 정리와 빌드를 중단한다.
- 첫 빌드 전에 24시간이 지난 미사용 빌드 캐시를 정리한다. 여유 공간은 로그에만 기록하고 빌드 시작과 진행을 제한하지 않는다.
  공간 부족 시 전체 캐시를 추가로 지우지 않는다. 정리 오류나 실제 Docker 쓰기 실패 시 게시를 중단한다. 이미지 태그, 컨테이너, 볼륨과 워커의 containerd 저장소는 정리하지 않는다.
  이전 빌드의 태그가 누적되어 공간이 부족하면 별도 검토가 필요하다. 로그의 availableKiB와 requiredKiB로 확인한다.
- publish.sh의 필수 인자는 이미지 태그, 전체 커밋, 검사한 로컬 이미지 ID 순이다.
  선택 인자 --check-only는 로그인 전에 종료한다. 게시 시에도 같은 ID를 다시 확인한다.
  재사용 이미지는 기존 digest로 호환성을 검사하며 새로 게시하지 않는다.
- Docker Hub의 다중 태그 쓰기는 원자적이지 않다. 게시된 이미지도 상대 이미지 재검증에 실패하면 CD 후보에서 제외한다.

### 게시 조건과 재시도

- 첫 실행은 성공 기준이 없으므로 11종을 모두 검사·빌드하고 게시를 보류한다. 기준 커밋을 찾지 못하면 이력을 복구한 뒤 재시도한다. 분류되지 않은 경로가 있으면 전체 검사·빌드 후 실패로 종료하며 규칙 보완 전까지 게시를 차단한다.
- 비공개 베이스 이미지의 읽기 권한은 팀 저장소의 `origin/dev` 잡에만 연결한다. 다른 브랜치에서 `spark-decision` 빌드 또는 API·ML 비교용 비공개 이미지 조회가 필요하면 자격 증명을 요청하기 전에 중단한다. 같은 `origin/dev` 잡에서 `CI_PUBLISH_ENABLED=true`를 설정해야 게시한다.
- 같은 태그에 다른 이미지 ID가 있거나 인증과 조회에 실패하면 해당 서비스의 게시와 후보 생성을 중단한다. 재빌드 결과가 다르면 충돌 원인을 확인하고 새 커밋으로 게시한다. 대기 중인 다른 서비스는 기존 승인과 잠금 정책을 따른다.
- `CD_TRIGGER_ENABLED=true`일 때 후보를 보관한 뒤 [별도 CD 잡](../README.md#서비스별-cd)에 전달한다. CD는 체크아웃과 후보의 커밋을 대조한다. 후보 파일만으로 승인 여부나 실제 배포 완료를 판단하지 않는다.

### 게시 중단 기간의 이미지 재검사 (#379-3)

- Jenkins의 직전 검사 성공 커밋은 계속 변경 파일 비교에 사용한다. 게시를 끈 신뢰된 dev 일반 실행에서 신규 이미지 검사를 모두 통과하면 [성공 기록 처리기](success.py)의 `ci-defer`가 기존 `team5-ci-success` PVC의 `success.json`에 `unpublished`를 병합한다. 서비스별 역할·커밋·빌드 번호만 기록하며 성공 digest와 CD 기록은 유지한다. 보관 파일은 `ci-unpublished.json`이다. 이 경로에서는 배포 후보를 만들지 않는다.
- 게시를 다시 켠 후 첫 일반 CI가 [계획 전용 파드](plan-ledger-agent.yaml)에서 PVC를 읽기 전용으로 조회한다. 새 변경과 CD 재검사 요청에 미게시 서비스를 합쳐 최신 dev 기준으로 검사하고 다시 빌드한다. 이전 커밋이나 같은 역할의 재사용 digest로 대체하지 않는다. 대기 내역은 `plan.json`의 `resumed_publications`에 남긴다. 플래그 변경 자체는 잡을 시작하지 않으므로 새 커밋이 없으면 일반 CI를 한 번 실행한다.
- 게시 결과 전체를 확인하고 성공 기록을 교체할 때 해당 서비스의 대기 항목을 함께 지운다. 검사·게시·기록 실패 시 기존 대기는 남는다. 미분류 경로, 사라진 선택 대상, 손상된 기록과 PVC 연결 실패는 게시 허가로 처리하지 않는다. 기존 성공 파일에 `unpublished`가 없으면 빈 목록으로 읽는다. 최초 게시나 이 기능 도입 전의 누락분은 비교 기준을 확보한 후 `FULL_REBUILD`로 확인한다.
- 대상은 서비스 이미지다. DAG와 설정 파일은 기존 별도 검토 절차를 따른다. [Argo CD 설정 검토](../README.md#argo-cd-자체-설정-검토-379-2)와 Discord 승인·배포 잠금은 그대로 적용한다.

## Redis와 Delta 실행 코드 대조

redis-consumer와 spark 빌드에서는 네트워크를 차단한 이미지의 /opt/data06 파일을 체크아웃과 비교한다. redis_kafka.py, refined.py, delta_memory.py, feature_history.py의 CRLF만 LF로 정규화한다. 누락·빈 파일·내용 차이가 있으면 게시를 중단한다.

GitOps에서는 기존 Redis 3개 멤버의 코드 검사와 함께 Delta 드라이버의 마운트 파일 3개를 CI 소스 SHA-256과 대조한다. Delta 처리 옵션 8개도 실행 환경과 비교한다. 불일치 시 기존 마운트를 제거하거나 체크포인트를 다시 만들지 않는다. 운영 조회 없이 두 저장소를 연결해 시험할 때는 GitOps의 validation/streams/test_streams.py를 사용한다.

## 장바구니·구매 전환 워커 첫 교체

**반영 순서** — 엔코아 Redis 검사 호환 변경 → GitOps 배치·초기화 기준 → 엔코아 워커 이미지 검사 변경. 두 엔코아 변경을 먼저 한 번에 병합했다면 GitOps 기준이 바뀐 뒤 이전 후보를 그대로 적용하지 않는다. 현재 main에서 후보를 재검증한다. 전환 준비 중에는 두 Application의 자동 동기화와 실제 CD 적용을 끈 상태로 둔다.

- `worker-image.sh`가 변경되면 CI는 `frontend`와 `conversion-worker`를 선정한다. 같은 병합에 다른 소스나 미게시 대상이 있다면 추가 이미지도 선정될 수 있다. 최초 빌드, 미분류 경로, 신뢰 조건 및 게시 플래그는 기존 규칙을 따른다.
- 소스 테스트가 끝난 뒤 두 이미지 ID를 각각 네트워크 없이 검사한다. 장바구니 명령 파일과 구매 전환 워커 파일을 이미지 안에서 읽고 체크아웃한 원본과 줄바꿈을 정규화해 비교한다. 실패하면 게시 단계로 넘어가지 않는다.
- 장바구니는 프론트와 `web`을 공유한다. 구매 전환은 `conversion-worker`를 쓴다. 후보 JSON의 대상을 바꾸지 않는다. 첫 교체는 승인받은 워커 하나의 GitOps 이미지 필드만 반영한다. 일반 CD로 전체 후보를 실행하면 프론트도 대상이 될 수 있다.

### 교체 전 오프라인 대조

저장소 루트에서 아래 형식으로 실행한다. `APP`은 `cart-worker` 또는 `conversion-request-worker`다. `BUILD`는 성공한 통합 CI 빌드 번호이고 두 SHA는 검토한 전체 40자리다. 같은 빌드의 원본 산출물을 사용한다. 기존 이미지가 실행 중인 시점의 Deployment, 소유 ReplicaSet, 파드 상태 전체를 Kubernetes List 형식으로 준비한다. Secret은 포함하지 않는다. 검토 대상 GitOps 커밋에서 해당 앱만 로컬로 렌더링한다.

```sh
python -B infra/srcs/kubernetes/ci-cd/dispatcher/worker_review.py \
  --app "$APP" --head "$DEV_SHA" --revision "$GITOPS_SHA" --build "$BUILD" \
  --candidate candidate.json --success ci-success.json \
  --live worker-live.json --rendered worker-rendered.yaml
```

출력은 검토용 기존 이미지와 후보 이미지다. Jenkins 성공 여부나 파일 출처를 원격 검증하지 않으며 승인, 성공 기록, 변경 파일도 만들지 않는다. 장바구니의 동일 태그에 digest를 추가하는 차이와 두 워커의 30초 → 90초 변경만 첫 교체의 알려진 차이로 인정한다. 기존 파드 종료에는 30초가 적용된다. 나머지 차이, 오래된 기준, 종료 중인 파드, 누락된 성공 기록은 교체 전에 해소한다.

### 승인과 첫 교체

1. 두 앱의 자동 동기화가 꺼져 있는지 다시 확인한다. 기존 digest와 배포 설정을 보관하고 이전 이미지를 다시 받을 수 있는지 확인한다. 승인자는 서비스, 기준 커밋, 대상 digest, 작업 중단 시간과 복구 방법을 검토한다. 기존 코드가 처리 완료 응답을 지원하지 않으면 정규 CD를 강행하지 않는다.
2. 승인받은 중단 창에서 신규 입력을 멈추고 진행 중인 처리를 확인한다. 장바구니는 DB의 `CartAction` 대기 건, 처리 중인 트랜잭션과 Redis 반영 결과를 확인한다. 구매 전환은 그룹·토픽, 파티션별 커밋 위치, 유효한 지연 지표, 진행·버퍼·지연 건수 0을 확인한다. 확인이 불가능하면 보류한다.
3. 해당 워커만 교체한다. 기존 파드가 종료되고 새 파드 한 개가 Ready이며 선언과 실행 digest가 일치하는지 확인한다. 중단 요청과 같은 토큰의 완료 응답, 취소 후 처리 재개를 시험한다. 장애 시 다음 전환을 중단하고 승인된 복구 절차로 기존 이미지와 설정을 복원한다. DB, Redis나 Kafka 소비 위치를 되돌리지 않는다.
4. 새 버전에서 처리 재개와 중복·누락 여부, Argo CD의 동기화와 정상 상태를 확인한다. GitOps 기준 커밋이 변했으면 나머지 워커의 후보도 재검증한다.

### 자동 동기화 전환 검사

기존 `argocd/gitops_cutover.py enable`의 입력에 `--worker-evidence <파일>`을 추가한다. `--live`에는 소유 ReplicaSet과 파드 전체를 포함한다. 근거 JSON은 `app`, 전환 직전의 GitOps `revision`, `worker_drain.identity`가 반환하는 `pod`(name, uid, container), 동일한 컨테이너의 `activity_probe.py` 결과인 `activity`로 구성한다. 실행 중인 파드의 관측값을 사용한다. 장바구니는 `redis_ok`, 구매 전환은 `metrics_valid`, 공통으로 `drain_supported`를 확인한다. 구형 태그, 파드 교체, 종료 중인 파드, 관측값 누락은 전환을 차단한다.

이 검사는 로컬 입력으로 활성화 변경안을 생성하는 단계다. 실제 동기화, 처리 종료와 재개, 데이터 정합성 및 승인 여부는 별도로 확인한다. 이후 정규 CD도 기존 승인·잠금·처리 완료 검사를 거친다.
