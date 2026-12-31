# 배포 설정 검사

Jenkins는 체크아웃한 커밋의 [필수 설정 목록](contracts.yaml)과 Kubernetes YAML을 이미지 빌드 전에 대조한다. 검사기에는 클러스터 접속 권한이 필요 없다. 이 폴더에는 Secret 원문, 실제 인증 파일, 운영 중인 실행의 오프셋을 넣지 않는다.

| 수동 검사 잡 | 검사 그룹 | 검사 대상 |
| --- | --- | --- |
| frontend | frontend | Django, 장바구니 워커, 화면 시계, 압축 포맷 |
| backend | backend, pipeline | FastAPI, 순위 판정 파일 해시, 구매 전환 워커, Redis 컨슈머, Spark, Delta, 재생기, 일 마감 |
| ml | airflow | Airflow 서버, 태스크 파드, 학습 이미지와 Git 커밋, MLflow |

[통합 CI](../dispatcher/Jenkinsfile)는 변경에 따른 서비스 테스트에 앞서 네 검사 그룹의 배포 설정을 모두 대조한다. 수동 backend 검사에는 공통 파이프라인 설정을 포함한다. 이 검사는 Kafka 메시지를 발행하거나 재생·학습을 시작하지 않는다.

[이미지 버전과 실행별 차이](versions.md)에서 기본 YAML의 digest, 외부 코드 ConfigMap, 로컬 점검 기록과 대조하는 방법을 확인한다.

## 설정을 바꾸는 위치

- [프론트](../../frontend/kustomization.yaml)와 [백엔드](../../backend/kustomization.yaml)의 일반 설정은 `configMapGenerator.literals`에서 바꾼다. Kustomize가 내용에 따라 이름을 생성하고 Deployment 참조도 갱신한다. 각각 디렉터리 전체를 `-k`로 렌더링한다. 개별 deployment.yaml에는 해시가 없는 생성 전 이름이 들어 있다.
- 화면은 `SCREEN_BEHAVIOR_SCOPE=live`로 실시간 행동을 전송한다. 백그라운드 재생 시계를 따르는 환경에서만 `auto`를 선택한다. 프론트와 Redis 컨슈머의 관심 상품 포맷은 `compressed`로 맞춘다.
- FastAPI의 기존 모델용 파일은 [ranking-selection.yaml](../../backend/ranking-selection.yaml)에서 읽는다. 파일 교체 시 조회 경로, ConfigMap 이름, 실제 파일의 SHA-256을 함께 검사한다. 새 모델의 자체 판정 파일은 모델 묶음이 관리한다.
- [pipeline-config](../../onprem/pipeline-config.yaml)에 데이터 파이프라인의 Kafka 브로커, 저장 형식, 구매 전환 워커 주소·토픽·소비자 그룹을 둔다. 이 리소스는 세 Argo CD 앱의 관리 범위 밖이다. 이 변경을 배포할 때에는 워커와 기본 데이터 서비스가 기동하기 전에 같은 네임스페이스에 준비한다. 일반 설정을 바꾸어도 기존 프로세스의 환경변수는 유지되므로 재생 중인 작업은 전환 시간을 별도로 정한다.
- `frontend-env`와 `backend-env`에는 현재 앱에서 읽는 DB·Redis·Kafka 접속 설정과 인증 정보를 유지한다. `recommendation-token`, `delta-rustfs-credentials`, Airflow·MLflow Secret도 별도로 관리한다. 새 공개 설정과 Secret에 같은 이름의 변수를 중복 정의하지 않는다.

## 로컬 확인

저장소 루트의 Python 가상환경에서 실행한다. kubectl이 설치되어 있으면 테스트에서 로컬 Kustomize 결과까지 확인한다.

```sh
python -m pip install -r infra/srcs/kubernetes/ci-cd/dispatcher/requirements.txt
python infra/srcs/kubernetes/ci-cd/config/check.py
python -m unittest discover -s infra/srcs/kubernetes/ci-cd/config/tests -v
kubectl kustomize infra/srcs/kubernetes/frontend
kubectl kustomize infra/srcs/kubernetes/backend
```

기본 검사는 Git에 선언한 참조만 확인한다. 외부에서 관리하는 Secret의 키 목록을 받으면 `--secret-keys`로 추가 대조한다. 파일은 Secret 이름과 키 이름 배열만 가진 YAML 매핑이다. 예를 들어 `recommendation-token: [recommendation_token]`과 같은 행을 그룹에 필요한 모든 Secret에 대해 작성한다. Jenkins에서 `CONFIG_SECRET_KEYS_FILE`에 에이전트가 읽을 수 있는 목록 파일 경로를 지정하면 같은 검사를 적용한다. 실제 값, 인코딩한 값, kubectl이 출력한 Secret 객체를 전달하지 않는다. 키의 유효성과 인증 성공 여부는 배포 환경에서 따로 확인한다.

## 재생 실행 선택

GitOps 렌더링 검사에서 Spark 판정과 Delta 적재는 `nov-full-20261212-run`을 참조한다. Redis도 해당 설정을 쓸 수 있다. Redis만 외부 `redis-consumer-run`을 쓸 때는 두 드라이버 모두 명시적으로 `replicas: 0`이어야 한다. 세 서비스의 Kafka 브로커가 같아야 하며, 각 서비스의 실행 ID·두 토픽·배속·보존 시간·시작 오프셋은 모두 같은 설정에서 읽어야 한다.

CI는 참조 구조만 확인한다. 정지된 드라이버의 이전 실행 ID와 시작 오프셋을 현재 Redis 값으로 덮어쓰지 않는다. 실제 전환 시에는 CD의 실행 ID, 소비자 그룹, Kafka 처리 위치 및 체크포인트 검사를 그대로 거친다.

기존 저장소의 [redis-consumer-run](../../onprem/redis-consumer-run.yaml)은 새 샘플 실행용이다. 공용 재생을 이어갈 때에는 실행 전용 ConfigMap을 사용한다. 실행 ID, 원본·정제 토픽, 배속, 이벤트 ID 보존 시간과 토픽별 시작 오프셋을 같은 파일에서 관리한다. 두 토픽의 파티션 번호는 0부터 연속이고 동일해야 한다. 보존 시간(초)을 배속으로 나눈 값이 600초를 초과해야 한다.

다음 명령은 기존 실행의 공개 설정 파일을 확인하고 세 Deployment용 Kustomize 전략적 병합 패치를 **표준 출력에만** 만든다. `run.yaml`은 해당 실행의 ConfigMap 파일로 지정한다.

```sh
python infra/srcs/kubernetes/ci-cd/config/check.py pipeline --run-config run.yaml --patch spark-decision
python infra/srcs/kubernetes/ci-cd/config/check.py pipeline --run-config run.yaml --patch delta-loader
python infra/srcs/kubernetes/ci-cd/config/check.py pipeline --run-config run.yaml --patch redis-consumer
```

패치는 실행 설정 참조만 바꾼다. 세 출력은 동일한 설정 파일에서 생성하고 각각 대상 overlay의 patches로 검토한다. 기존 체크포인트, 복구 CronJob, 전용 이미지와 리소스 옵션을 대조한 뒤 전환한다. 실행 중인 드라이버를 중복 기동하거나 재생 Job을 재생성하지 않는다. [기존 nov-full 전용 설정](../../overlays/spark-nov-full/README.md)은 별도 경로로 유지한다.

## Airflow 동기화 범위

[Airflow Application](../argocd/apps/airflow.yaml)의 `ignoreDifferences`는 기존 ConfigMap의 실행별 입력 11개에만 적용한다.
`RespectIgnoreDifferences=true`를 유지한다. 처음 생성하는 ConfigMap에는 보존할 기존 값이 없으므로, 재생 ID·마감 시각·간격과 입력 경로를 준비한 뒤 DAG를 활성화한다.

| 관리 주체 | 항목 | 확인 기준 |
| --- | --- | --- |
| 학습 릴리스 | `ML_TRAINING_GIT_COMMIT` | [학습 릴리스](../../airflow/worker-release.yaml)의 `gitCommit`을 Kustomize가 `airflow-config`와 학습 파드에 주입한다. 이미지의 전체 커밋과 일치해야 한다. |
| Git | `ML_REQUIRE_CUTOFF_MANIFESTS`, `ML_SHARED_QUALITY_CHECKER_ROOT` | [학습 설정](../../airflow/components.yaml)에서 각각 `1`과 `/opt/mlo/data-pipeline`을 사용한다. |
| 실행 환경 | `ML_RETRAINING_OUTPUT_ROOT` | 공유 볼륨의 기존 출력 경로를 유지한다. |
| 재생 담당자 | `REPLAY_RUN_ID`, `REPLAY_FIRST_CUTOFF_UTC`, `REPLAY_INTERVAL_HOURS` | 같은 재생을 이어갈 때 세 값을 보존한다. |
| 모델·실험 담당자 | 추천 입력 경로·SHA-256, 구매 전환 명세·샘플·스냅샷·SHA-256, `MLFLOW_EXPERIMENT_ID` | 기존 승인 입력과 실험 ID를 보존한다. 마감별 입력 검사는 계속 수행한다. |

[공통 검사기](../argocd/airflow_policy.py)는 CI에서 Git의 Application을, ML 배포 시에는 Argo CD에서 읽은 Application을 검사한다.
기존 규칙이 다르거나 설정 패치가 학습 정책이나 파드 템플릿을 덮으면 ML 릴리스 패치와 동기화 전에 중단한다. 설정을 자동 삭제하지 않는다.
이 세 ConfigMap에 별도 패치가 필요하면 명시적인 이름과 JSON Patch를 사용한다. 허용되는 변경은 위의 실행별 값과 개별 라벨·주석이다.

### 기존 설치를 전환할 때

1. 기존 Application의 비교 예외와 Kustomize 패치 원문, 실행별 입력을 보관한다. 공유 저장소 경로가 유효한지 확인한다.
2. `airflow-executor`의 `pod_template_file.yaml` 전체 패치에서 필요한 마운트·리소스가 Git에 반영됐는지 대조한다. `airflow-training`의 마감 검증 패치도 비교한다. 같은 값이어도 중복 패치는 이후 Git 변경을 가릴 수 있다.
3. 재생·학습 작업이 안전하게 끝난 뒤 충돌하는 패치만 별도로 정리한다. 컨트롤러 이미지와 학습 릴리스 패치를 일괄 삭제하지 않는다. [일 배치 전용 템플릿](../dispatcher/README.md#일-배치-제어-이미지)도 먼저 준비한다.
4. Application 자체에 새 규칙을 반영하고 동기화 전에 예상 차이를 확인한다. 기존 실행 입력이 보존되고 학습 릴리스·ConfigMap·실행 템플릿의 커밋이 일치해야 한다. 이미 실행 중인 파드의 환경변수는 ConfigMap 갱신만으로 바뀌지 않는다.

## 별도 CD에서 Airflow 학습 이미지 변경

CI는 배포 후보를 저장하고 종료한다. 아래 내용은 별도 배포 단계에서 사용한다.

[배포 스크립트](../argocd/deploy-image.sh)는 Argo CD에서 현재 Application을 읽고 [공통 릴리스 검사기](../argocd/image_release.py)로 JSON Patch를 만든다. `ml-train-sha-<40자리 커밋>@sha256:<64자리 해시>` 형식을 확인하고 digest를 유지한다. `airflow-worker-release`의 이미지와 커밋을 함께 갱신한다. 다른 패치의 위치와 내용은 유지한다. 기존 항목이 없으면 추가한다. 기존 항목의 형식이 다르거나 중복되거나 조회 이후 리소스 버전이 달라지면 동기화 전에 중단한다.

ML 배포 에이전트의 Python 컨테이너에는 Python 3과 SSH 클라이언트가 필요하다. 기존 배포 계정으로 `argocd app get airflow -o json`, JSON Patch, sync를 사용할 수 있어야 한다. 실패 시 현재 Application과 대상 커밋을 다시 비교한다. 전체 patches 배열을 덮어쓰지 않는다.

### 재학습 중 ML 이미지 교체 보류

[배포 스크립트](../argocd/deploy-image.sh)의 `airflow` 경로에서만 [상태 검사](../argocd/retraining_guard.py)를 실행한다. CI의 검사·게시, 웹과 API 배포는 이 대기를 거치지 않는다. 프론트와 백엔드는 기존 Argo CD 접근 권한을 사용한다.

먼저 [공통 재학습 DAG](../../airflow/dags/common_model_retraining.py)와 [재생 DAG](../../airflow/dags/replay_automation.py)의 새 버전을 반영한다. 스케줄러와 태스크가 같은 `airflow-shared` 볼륨의 파일을 볼 수 있어야 한다. 제어 서버에서 `flock`, `timeout`, `kubectl` 및 `default`의 Airflow 스케줄러 컨테이너에 대한 exec 권한이 필요하다. 이 권한은 별도 CD 계정에 한정한다. 메타데이터 DB 자격 증명은 컨테이너 안에 둔다.

1. Airflow 3.4 PostgreSQL 메타데이터를 읽기 전용으로 조회한다. `common_model_retraining`의 미완료 실행, 미완료 태스크, `replay_automation`의 `export_retraining`·`refresh_materials`·`trigger_training`이 대기 또는 실행 중이면 30초 간격으로 기본 60회 재시도한다. `ML_RELEASE_RETRIES=0`은 즉시 보류한다. 대기 한도 도달과 잠금 충돌은 종료 코드 75다. DAG 누락·파싱 오류·상태 조회 실패 시 배포를 중단한다.
2. 대기 후 Application을 다시 읽는다. 제어 서버에서 동시 배포를 막고 스케줄러가 `/opt/airflow/shared/.ml-image-release` 파일을 배타적으로 만든 다음 한 번 더 조회한다. 이미 시작한 실행이 있으면 이번에 생성한 파일을 회수하고 패치 전에 끝낸다. 이 파일이 있으면 자동 요청은 마감을 예약하기 전에 건너뛰고, 수동 요청의 첫 태스크는 30초 후로 재예약한다.
3. 이미지와 커밋을 함께 패치하고 동기화한다. 스케줄러에 마운트된 `pod_template_file.yaml`에서 `base` 이미지 digest 포함 전체 주소와 `ML_TRAINING_GIT_COMMIT`이 모두 일치하면 보류를 해제한다. 이 경로 밖에서 실행하는 직접 패치·동기화에는 이 보호가 적용되지 않는다.

패치·동기화 결과가 불분명하거나 180초 안에 템플릿 반영을 확인하지 못하면 보류 파일을 유지한다. 먼저 동시 배포가 없는지 확인하고 Application 패치, `airflow-worker-release`, 실제 스케줄러 템플릿을 대조한다. 의도한 버전으로 동기화가 끝났다면 아래 명령으로 같은 후보를 다시 확인하고 보류를 해제한다. 제어 서버의 저장소 루트에서 실행하며 `<검증한 전체 이미지 주소>`에는 해당 후보의 digest를 포함한다.

```sh
kubectl -n default exec -i deployment/airflow -c scheduler -- python -B - finish '<검증한 전체 이미지 주소>' < infra/srcs/kubernetes/ci-cd/argocd/retraining_guard.py
```

패치 자체가 거절돼 이전 버전을 유지하기로 했다면 진행 중인 동기화가 없고 세 곳 모두 이전 버전임을 확인한 후 담당자가 해당 보류 파일만 회수한다. 재학습 요청 파일, 재생 실행 ID와 체크포인트는 변경하지 않는다.
