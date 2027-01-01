# Airflow 재학습 DAG

Airflow 3.4.0에서 공통 학습 DAG를 구성한다. 추천과 구매 전환 모델은 동일한 스냅샷·품질 감사·재생 학습 마감을 사용한다. 공통 학습 DAG는 한 번에 실행 하나와 태스크 하나를 허용한다.

| 위치 | 실행 내용 | CPU / 메모리 요청 |
|---|---|---|
| 상시 서버 파드 1개 | API·화면, 스케줄러, DAG 프로세서 | 합계 150m / 1,229Mi (약 1.2 GiB) |
| 작업 중 태스크 파드 | KubernetesExecutor가 생성하고 성공하면 정리 | 파드당 1,500m / 7Gi |
| 외부 PostgreSQL | 전용 Airflow DB에 DAG·실행 이력·상태 저장 | 기존 DB 서버 |
| 외부 공유 저장소 | `airflow-shared` PVC에 태스크 로그, 고정된 학습 입력과 모델별 작업 결과 저장 | ReadWriteMany |

서버 요청량은 이전 VM 측정에 맞춘 초깃값입니다. 이번 서버의 세 프로세스가 함께 뜨는 시점의 피크는 배포 후 확인합니다. 태스크 공통 템플릿은 추천·구매 전환 중 큰 쪽의 시험 요청량인 7 GiB를 사용합니다. [측정 근거](../architecture/cost/AWS·홈서버_Kubernetes_비용_계산.md) · [태스크 파드 템플릿과 권한](../../srcs/kubernetes/airflow/executor.yaml)

하이브리드 학습은 [#432의 Airflow 실행 위치 설정과 검증](../ansible/hybrid.md#5-airflow에서-학습과-비교만-보내기)을 참고합니다. 현재 GitOps 릴리스에 적용하는 절차입니다. 아래 VM 설치 예시와 릴리스가 다릅니다.

하이브리드 설계에서는 내부 Airflow가 필요할 때 AWS 학습 EC2와 배스천을 기동하고, 결과를 내부 MLflow·RustFS에 기록한 뒤 두 인스턴스를 중지합니다. 이 문서의 매니페스트는 On-Premises KubernetesExecutor 구성이며, EC2 기동·중지 작업은 현재 DAG에 포함되어 있지 않습니다. [환경별 설계 안내](../../README.md)

## 이미지와 저장소 준비

공용 서버(API·스케줄러·DAG 프로세서)는 `airflow-control` 이미지를 사용한다. 공통 학습 작업은 `worker-release.yaml`에서 주입하는 `ml-train` 이미지를 사용한다. 날짜 경계 작업은 별도 `airflow-task` 템플릿에서 실행된다. [Kustomize 설정](../../srcs/kubernetes/airflow/kustomization.yaml) · [학습 워커 리비전](../../srcs/kubernetes/airflow/worker-release.yaml)

Airflow 서버 이미지 준비는 저장소 루트에서 다음 명령으로 시작한다. 빌드하는 커밋에 PR #354가 포함되어야 하며 서버 이미지에 들어간 `targets.json`을 #358 워커 소스의 같은 파일과 대조한다.

```sh
REV=$(git rev-parse HEAD)
sh infra/srcs/kubernetes/ci-cd/build/build.sh build "$REV" airflow
TAG=team5-ci-local:airflow-control-sha-$(printf %.7s "$REV")
sh infra/srcs/kubernetes/ci-cd/dispatcher/smoke.sh airflow "$TAG" "$REV"
docker run --rm --network none --entrypoint python3 "$TAG" -c 'import hashlib; from pathlib import Path; print(hashlib.sha256(Path("/opt/mlo/ml/retraining/targets.json").read_text().encode()).hexdigest())'
git show 058ed6fb2b11f3194eab878c088db807b635df12:ml/retraining/targets.json | sha256sum
```

검증한 서버 이미지의 소스 커밋과 레지스트리 digest를 배포 승인 때 기록한다. 공용 Argo CD에 기존 이미지 오버라이드가 있으면 렌더링 결과의 API·스케줄러·DAG 프로세서·초기화 컨테이너를 모두 대조한다. 이 갱신에서 #358 학습 이미지 핀은 유지한다. [성능 하락 요청·마감 감사·279번 시험 절차](../../../mlops/deploy/airflow/README.md#252번-성능-하락-요청과-282번-입력-확인)

| 항목 | 내용 |
|---|---|
| `airflow-metadata` Secret | `AIRFLOW__DATABASE__SQL_ALCHEMY_CONN`(PostgreSQL 쓰기 주소를 포함한 `postgresql+psycopg2://…/airflow` DSN), `AIRFLOW__CORE__FERNET_KEY`, `AIRFLOW__API_AUTH__JWT_SECRET`, `AIRFLOW__API__SECRET_KEY`. 기존 Fernet 키는 DB와 함께 보존하고 JWT·API 키는 서버 프로세스들이 같은 값을 사용합니다. |
| `airflow-login` Secret | `passwords.json`에 SimpleAuthManager의 `admin`을 키로, 실제 비밀번호를 값으로 넣은 JSON 객체를 둡니다. 초기화 컨테이너가 API 전용 쓰기 가능 볼륨에 복사합니다. 비밀번호 변경 시 Secret을 갱신하고 서버 파드를 교체합니다. |
| `airflow-shared` PVC | 외부 RWX 스토리지를 `/opt/airflow/shared`에 마운트합니다. UID/GID 1000이 `logs/`, `retraining/`에 쓸 수 있어야 합니다. 추천 입력 명세와 참조 파일은 모든 태스크에서 같은 경로로 읽을 수 있게 둡니다. |
| `airflow-model-access` Secret | 태스크에서 쓰는 `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `REC_POSTGRES_DSN`. 임시 S3 인증이면 `AWS_SESSION_TOKEN`도 포함합니다. S3 권한은 품질 감사 읽기와 모델 계약의 마감 기록·시험 묶음·모델 게시 경로에 맞춥니다. |
| `recommendation-token` Secret | 백엔드와 같은 `recommendation_token` 키를 사용합니다. 태스크가 `http://backend/internal/model-version/{name}`에서 실제 서빙 버전과 묶음 체크섬을 확인합니다. |

Fernet 키는 `cryptography.fernet.Fernet.generate_key()` 형식으로 준비하고, JWT·API 키에는 서로 독립적인 난수를 사용합니다. 실제 값은 Secret으로 전달합니다. [Airflow JWT 설정](https://airflow.apache.org/docs/apache-airflow/stable/security/jwt_token_authentication.html)

## 배포 및 DAG 확인

서버·워커 파드의 모든 이미지 참조와 외부 DB·PVC를 준비한 뒤 `NS`에 대상 네임스페이스를 지정합니다.

```sh
kubectl -n "$NS" apply -f srcs/kubernetes/airflow/
kubectl -n "$NS" rollout status deployment/airflow
kubectl -n "$NS" logs deployment/airflow -c dag-processor
kubectl -n "$NS" port-forward service/airflow 8080:8080
```

브라우저에서 `http://127.0.0.1:8080`에 로그인해 `common_model_retraining`의 추천·구매 전환 태스크를 확인합니다. 서버가 준비됐어도 최초 DAG 파싱에는 시간이 걸릴 수 있습니다. DB 초기화 오류는 `-c migrate`, 워커 생성 오류는 `-c scheduler` 로그에서 확인합니다. RBAC은 배포 네임스페이스의 파드 관리와 파드 로그 조회 권한을 부여하며, 이 권한에 쓰는 서비스 계정 토큰은 스케줄러에 마운트합니다. [KubernetesExecutor](https://airflow.apache.org/docs/apache-airflow-providers-cncf-kubernetes/10.25.0/kubernetes_executor.html)

## 학습 실행

1. 같은 네임스페이스의 MLflow Service 주소 `http://mlflow:5000`이 학습 워커의 기본 `MLFLOW_TRACKING_URI`입니다. `airflow-training` ConfigMap에 MLflow에서 확인한 `MLFLOW_EXPERIMENT_ID`, 서빙과 일치하는 `MODEL_PREFIX`, 추천 입력 명세 경로 `ML_RECOMMENDATION_INPUT_MANIFEST`와 `ML_RECOMMENDATION_INPUT_SHA256`을 지정합니다. 한 DAG 실행이 끝날 때까지 워커의 설정과 입력 파일을 유지합니다. [학습 설정](../../srcs/kubernetes/airflow/components.yaml) · [MLflow 준비와 연결 확인](../mlflow/README.md)
2. 구매 워커는 `ml.retraining.conversion_worker:create_worker`를 사용한다. 정기·성능 하락 자동 요청의 두 모델 입력은 마감별 명세로 고정한다.
3. 일 마감 Job은 PVC에 검사별 Delta 감사와 `verification.json`을 남깁니다. 공통 DAG의 `quality`는 RustFS의 `quality/<run_id>/<snapshot_id>/<audit_attempt>.json`을 읽습니다. 실행 전에 데이터 생산자가 같은 스냅샷의 **실제 검사 결과**를 dev의 `publish_audit`로 게시해야 합니다. 승인된 요청의 `delta_versions`가 그 감사의 전체 버전 맵과 일치해야 합니다. [품질 감사 게시·조회 코드](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/mlops/quality_publication.py)
4. 두 모델의 현재 버전·추천 코드 커밋·구매 평가 구간과 공통 `run_id`, `snapshot_id`, `audit_attempt`, `sample_version`, `delta_versions`, `mode`, `cutoff_utc`가 들어 있는 승인된 요청 JSON을 사용합니다. 재생 시각 기준 운영 168시간·시연 6시간의 기동 신호는 호출 측에서 보냅니다. DAG는 `schedule=None`입니다.

아래 명령은 로컬 `request.json`을 읽어 같은 실행 ID로 DAG를 트리거합니다. 대상 네임스페이스의 모델 학습·게시 작업이 시작될 수 있습니다.

```sh
RUN_ID=$(jq -er '.run_id' request.json)
kubectl -n "$NS" exec -i deployment/airflow -c api -- sh -ec \
  'exec airflow dags trigger common_model_retraining --run-id "$1" --conf "$(cat)"' sh "$RUN_ID" < request.json
kubectl -n "$NS" get pods -l app=airflow-task
```
