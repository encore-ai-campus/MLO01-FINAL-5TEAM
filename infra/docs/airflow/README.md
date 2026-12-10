# Airflow 재학습 DAG

Airflow 3.4.0에서 `common_model_retraining`을 실행합니다. DAG는 `dev` 커밋 `0331c7317a2eeb65b13cafcff90fe4b991eaf3aa`의 공통 팩토리로 등록합니다. 추천과 구매 전환 모델이 같은 스냅샷·품질 감사·재생 마감 시각을 사용합니다. DAG 실행은 한 번에 1개, 전체 17개 태스크 중 실행 가능한 태스크도 한 번에 1개입니다. 두 모델 사이의 고정 선후 순서는 지정하지 않습니다. [DAG 원본](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/mlops/retraining_dag.py) · [모델 태스크](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/ml/retraining/airflow_tasks.py)

| 위치 | 실행 내용 | CPU / 메모리 요청 |
|---|---|---|
| 상시 서버 파드 1개 | API·화면, 스케줄러, DAG 프로세서 | 합계 150m / 1,229Mi (약 1.2 GiB) |
| 작업 중 태스크 파드 | KubernetesExecutor가 생성하고 성공하면 정리 | 파드당 1,500m / 7Gi |
| 외부 PostgreSQL | 전용 Airflow DB에 DAG·실행 이력·상태 저장 | 기존 DB 서버 |
| 외부 공유 저장소 | `airflow-shared` PVC에 태스크 로그, 고정된 학습 입력과 모델별 작업 결과 저장 | ReadWriteMany |

서버 요청량은 이전 VM 측정에 맞춘 초깃값입니다. 이번 서버의 세 프로세스가 함께 뜨는 시점의 피크는 배포 후 확인합니다. 태스크 공통 템플릿은 추천·구매 전환 중 큰 쪽의 시험 요청량인 7 GiB를 사용합니다. [측정 근거](../architecture/cost/AWS·홈서버_Kubernetes_비용_계산.md) · [태스크 파드 템플릿과 권한](../../srcs/kubernetes/airflow/executor.yaml)

하이브리드 설계에서는 내부 Airflow가 필요할 때 AWS 학습 EC2와 배스천을 기동하고, 결과를 내부 MLflow·RustFS에 기록한 뒤 두 인스턴스를 중지합니다. 이 문서의 매니페스트는 On-Premises KubernetesExecutor 구성이며, EC2 기동·중지 작업은 현재 DAG에 포함되어 있지 않습니다. [환경별 설계 안내](../../README.md)

## 이미지와 저장소 준비

현재 인프라 브랜치의 `infra/`에서 실행합니다. `DEV_ROOT`는 위 커밋을 체크아웃한 팀 저장소의 절대 경로입니다. 서버와 태스크 파드가 함께 사용하는 `seonghyeonjo2/final-project:airflow-v1`에는 공통 DAG 코드, 추천 워커, Kubernetes 공급자 10.25.0이 들어갑니다.

```sh
docker build --target airflow -t final-project/airflow:3.4.0-ubuntu24.04 srcs/support/compatibility
docker build -t team5/airflow-dev:0331c73 -f "$DEV_ROOT/mlops/deploy/airflow/Dockerfile" "$DEV_ROOT"
docker build -t seonghyeonjo2/final-project:airflow-v1 srcs/kubernetes/airflow
```

직접 빌드한 경우 해당 이미지 태그를 팀 Docker Hub에 게시합니다. 서버와 태스크 파드는 모두 배포 네임스페이스의 [이미지 다운로드 Secret](../kubernetes/serving.md#비공개-docker-hub-이미지-인증)을 참조합니다. 같은 네임스페이스에 다음 항목을 준비합니다. Airflow 전용 PostgreSQL DB와 계정은 사전에 만들고, 그 계정에 **해당 DB의 Airflow 테이블을 생성·변경할 권한**을 부여합니다. 서버 파드의 `migrate` 초기화 컨테이너가 `airflow db migrate`를 실행합니다.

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
kubectl -n "$NS" apply -k srcs/kubernetes/airflow/
kubectl -n "$NS" rollout status deployment/airflow
kubectl -n "$NS" logs deployment/airflow -c dag-processor
kubectl -n "$NS" port-forward service/airflow 8080:8080
```

브라우저에서 `http://127.0.0.1:8080`에 로그인해 `common_model_retraining`의 추천·구매 전환 태스크를 확인합니다. 서버가 준비됐어도 최초 DAG 파싱에는 시간이 걸릴 수 있습니다. DB 초기화 오류는 `-c migrate`, 워커 생성 오류는 `-c scheduler` 로그에서 확인합니다. RBAC은 배포 네임스페이스의 파드 관리와 파드 로그 조회 권한을 부여하며, 이 권한에 쓰는 서비스 계정 토큰은 스케줄러에 마운트합니다. [KubernetesExecutor](https://airflow.apache.org/docs/apache-airflow-providers-cncf-kubernetes/10.25.0/kubernetes_executor.html)

## 학습 실행

1. 같은 네임스페이스의 MLflow Service 주소 `http://mlflow:5000`이 학습 워커의 기본 `MLFLOW_TRACKING_URI`입니다. `airflow-training` ConfigMap에 MLflow에서 확인한 `MLFLOW_EXPERIMENT_ID`, 서빙과 일치하는 `MODEL_PREFIX`, 추천 입력 명세 경로 `ML_RECOMMENDATION_INPUT_MANIFEST`와 `ML_RECOMMENDATION_INPUT_SHA256`을 지정합니다. 한 DAG 실행이 끝날 때까지 워커의 설정과 입력 파일을 유지합니다. [학습 설정](../../srcs/kubernetes/airflow/components.yaml) · [MLflow 준비와 연결 확인](../mlflow/README.md)
2. **구매 전환 워커 경로는 미정입니다.** 구현과 의존성이 포함된 이미지를 준비한 뒤 `ML_CONVERSION_WORKER_FACTORY`에 실제 `모듈:함수`를 지정합니다. 현재 빈 설정에서도 DAG가 등록되며, 두 모델의 학습을 모두 완료하려면 이 설정이 필요합니다. [dev 워커 연결 계약](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/ml/retraining/README.md)
3. 일 마감 Job은 PVC에 검사별 Delta 감사와 `verification.json`을 남깁니다. 공통 DAG의 `quality`는 RustFS의 `quality/<run_id>/<snapshot_id>/<audit_attempt>.json`을 읽습니다. 실행 전에 데이터 생산자가 같은 스냅샷의 **실제 검사 결과**를 dev의 `publish_audit`로 게시해야 합니다. 승인된 요청의 `delta_versions`가 그 감사의 전체 버전 맵과 일치해야 합니다. [품질 감사 게시·조회 코드](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/mlops/quality_publication.py)
4. 두 모델의 현재 버전·추천 코드 커밋·구매 평가 구간과 공통 `run_id`, `snapshot_id`, `audit_attempt`, `sample_version`, `delta_versions`, `mode`, `cutoff_utc`가 들어 있는 승인된 요청 JSON을 사용합니다. 재생 시각 기준 운영 168시간·시연 6시간의 기동 신호는 호출 측에서 보냅니다. DAG는 `schedule=None`입니다.

아래 명령은 로컬 `request.json`을 읽어 같은 실행 ID로 DAG를 트리거합니다. 대상 네임스페이스의 모델 학습·게시 작업이 시작될 수 있습니다.

```sh
RUN_ID=$(jq -er '.run_id' request.json)
kubectl -n "$NS" exec -i deployment/airflow -c api -- sh -ec \
  'exec airflow dags trigger common_model_retraining --run-id "$1" --conf "$(cat)"' sh "$RUN_ID" < request.json
kubectl -n "$NS" get pods -l app=airflow-task
```

## Jenkins에서 학습 이미지 배포

ML Jenkins 잡은 모델 테스트를 통과한 이미지를 Docker Hub에 ml-train-sha-<전체 커밋> 태그로 게시합니다. ARGOCD_DEPLOY_ENABLED=true인 잡은 기존 배포용 SSH 자격 증명으로 Argo CD의 airflow Application을 동기화합니다. 배포 계정에는 airflow Application 조회·갱신·동기화 권한이 필요합니다.

Argo CD는 airflow-executor ConfigMap의 작업 파드 템플릿에서 이미지와 ML_TRAINING_GIT_COMMIT을 갱신합니다. 변경이 마운트에 반영된 뒤 생성하는 태스크 파드에 새 버전이 적용됩니다. Airflow 서버 이미지와 이미 생성된 태스크 파드의 이미지 버전은 유지됩니다.
