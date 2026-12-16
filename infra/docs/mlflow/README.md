# MLflow 추적 서버

Airflow 학습 파드가 같은 네임스페이스의 `http://mlflow:5000`으로 실험 지표와 모델 버전을 기록합니다. Kubernetes는 MLflow 파드 1개에 CPU 150m와 메모리 2151Mi(약 2.1 GiB)를 요청합니다. 서버는 `dev`의 MLflow 3.18.0 이미지를 사용하며 워커 프로세스 1개로 실행합니다. [원본 Dockerfile](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/mlops/deploy/mlflow/Dockerfile) · [원본 Compose 설정](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/mlops/deploy/mlflow/compose.yaml)

| 보관 대상 | 저장 위치 | 배포 전 준비 |
|---|---|---|
| 실험, 실행 기록, 모델 버전·별칭 | 클러스터 외부 PostgreSQL의 `mlflow` DB | 쓰기 가능한 DSN과 해당 DB에서 테이블을 생성·갱신할 수 있는 계정 |
| 학습 파드가 MLflow를 통해 업로드한 모델 파일 | RustFS `http://192.168.0.83:9000`의 `s3://team5-shop-test/rec/` | 해당 경로에 접근할 수 있는 S3 키와 네트워크 연결 |

매니페스트의 기본 상태는 복제본 1개 상시 기동입니다. 하이브리드 설계에서도 MLflow 메타데이터와 모델 파일은 내부에 보관합니다. AWS 학습 EC2에서 접근할 때에는 내부 MLflow로 도달하는 주소와 연결 경로가 필요합니다. 별도 호스트명을 사용한다면 매니페스트의 `MLFLOW_SERVER_ALLOWED_HOSTS`에도 해당 호스트와 포트를 반영합니다. 아래의 `http://mlflow:5000`은 같은 Kubernetes 네임스페이스에서 사용하는 주소입니다. [환경별 설계 안내](../../README.md)

두 저장소를 유지하면 파드를 교체해도 같은 실험과 모델을 다시 조회할 수 있습니다. 기존 실험을 이어갈 때는 원래 DB와 버킷을 사용하고 실험의 아티팩트 URI도 확인합니다. `mlflow-artifacts:/`로 시작하는 실험은 서버를 통해 파일을 전송합니다.

## 이미지와 Secret 준비

인프라 브랜치의 `infra/`에서 실행합니다. `DEV_ROOT`는 원본 커밋 `0331c73`을 체크아웃한 저장소 경로입니다. Deployment는 `seonghyeonjo2/final-project:mlflow-v1`을 사용합니다.

```sh
docker build -t seonghyeonjo2/final-project:mlflow-v1 "$DEV_ROOT/mlops/deploy/mlflow"
```

직접 빌드한 경우 해당 이미지 태그를 팀 Docker Hub에 게시합니다. `NS`는 Airflow와 같은 네임스페이스이며 [이미지 다운로드 Secret](../kubernetes/serving.md#비공개-docker-hub-이미지-인증)이 있어야 합니다. `MLFLOW_ENV_FILE`은 아래 세 키를 `이름=값` 형식으로 담은 로컬 비공개 파일의 경로입니다. 값 양끝에 따옴표를 붙이지 않습니다.

| Secret 키 | 값 |
|---|---|
| `MLFLOW_BACKEND_STORE_URI` | 현재 PostgreSQL 쓰기 주소를 사용하는 `postgresql+psycopg://사용자:URL인코딩한비밀번호@호스트:포트/mlflow` |
| `AWS_ACCESS_KEY_ID` | MLflow 서버가 사용할 RustFS 액세스 키 |
| `AWS_SECRET_ACCESS_KEY` | 해당 RustFS 시크릿 키 |

```sh
kubectl -n "$NS" create secret generic mlflow-env --from-env-file="$MLFLOW_ENV_FILE"
kubectl -n "$NS" apply -f srcs/kubernetes/mlflow/components.yaml
kubectl -n "$NS" rollout status deployment/mlflow
kubectl -n "$NS" port-forward service/mlflow 5000:5000
```

포트 포워딩 중 다른 터미널에서 `curl -fsS http://127.0.0.1:5000/health`로 응답을 확인하고, 브라우저에서 `http://127.0.0.1:5000`을 엽니다. 학습에 사용할 실험을 선택하거나 생성해 그 ID를 Airflow의 `MLFLOW_EXPERIMENT_ID`에 지정합니다. [Airflow 학습 설정](../airflow/README.md#학습-실행)

이미 Airflow를 배포한 환경에서는 다음 명령으로 기존 학습 설정 중 접속 주소만 갱신합니다. 새로 생성되는 학습 파드부터 이 주소를 읽습니다.

```sh
kubectl -n "$NS" patch configmap airflow-training --type=merge -p '{"data":{"MLFLOW_TRACKING_URI":"http://mlflow:5000"}}'
```

Airflow 학습 전에 MLflow의 `/health` 응답과 실험 ID를 확인합니다. Airflow DAG는 MLflow Deployment의 복제 수를 변경하지 않습니다.
