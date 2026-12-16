# PC 1에 MLflow 서버 배포하기

PC 1의 Ubuntu VM `k8s-master`에 Docker Compose로 MLflow 3.18.0 컨테이너 하나를 띄운다. 학습 코드와 Airflow는 같은 MLflow 주소를 사용한다. MLflow는 실험 기록과 등록 모델 버전을 PostgreSQL에 쓰고, 모델 파일은 83번 RustFS에 저장한다.

```text
학습 코드 · Airflow
    └── MLflow       192.168.0.233:5000   실험 추적·모델 등록
          ├── PostgreSQL 쓰기 주소  192.168.0.231:5000   실행 기록·지표·버전·태그·별칭
          └── RustFS S3 API         192.168.0.83:9000    MLmodel·모델 파일
```

## 현재 검증 결과

2026-12-01에 팀 PC에서 MLflow 3.18.0에 접속해 `rec_infra_smoke` 버전 `1`을 등록했다. RustFS 키 없이 MLflow에 접속한 클라이언트로 등록 버전을 다시 읽어 두 입력에서 `[2.0, 2.0]`을 얻었다. 버전 태그 5개와 `candidate` 별칭도 확인했다. [MLflow 실행 기록](http://192.168.0.233:5000/#/experiments/1/runs/d6ff8851a8e747e6bcee95318295e22b)

PC 1에서는 같은 버전의 `MLmodel`(1,043바이트)과 `model.skops`(4,576바이트)를 RustFS에서 직접 읽었다. 등록 워커용 설정으로 측정 결과를 `s3://team5-shop-test/trials/_infra_checks/d6ff8851a8e747e6bcee95318295e22b/measurement.json`에 썼다. MLflow 실행에 첨부한 사본과 원본의 SHA-256이 일치했다. 확인 시각은 `2026-12-01T01:20:39Z`다. [RustFS 모델 파일](http://192.168.0.83:9001/rustfs/console/browser/?bucket=team5-shop-test&key=rec%2F1%2Fmodels%2Fm-1fe998cb2c54419eac0b6f7fa14ceebc%2Fartifacts%2F) · [측정 로그](http://192.168.0.233:5000/api/2.0/mlflow-artifacts/artifacts/1/d6ff8851a8e747e6bcee95318295e22b/artifacts/infra/measurement.json)

PostgreSQL 연결은 앞선 시험에서 `tracking_probe=1.0`과 실행 상태 `FINISHED`를 `mlflow` DB에서 대조했다. 이번 모델은 인프라 검증용 합성 모델이다. 추천·구매 전환 모델 등록과 각 `current.json`을 통한 API 로딩은 별도 작업이다. [DB 연결 시험 실행](http://192.168.0.233:5000/#/experiments/1/runs/3b3f9de1ecaa4d91a45023883b60fa90)

## 파일 구성

추천·구매 전환 모델의 [공용 Airflow 실행 안내](deploy/airflow/README.md)와 [재생 일 배치·자동 재학습 설정](deploy/airflow/replay.md)을 참고한다. 아래 주소와 Compose 명령은 VM에 설치한 MLflow 기준이다. Kubernetes의 Airflow에서는 `airflow-training`의 `MLFLOW_TRACKING_URI`를 확인한다.

```text
mlops/
├── README.md
├── deploy/mlflow/
│   ├── Dockerfile         # Python 3.12, MLflow, PostgreSQL·S3 드라이버
│   ├── compose.yaml       # 서버 실행, 포트, 환경 변수, 상태 검사
│   ├── .env.example       # 설정 양식
│   ├── .env               # PC 1에서 생성하는 실제 접속 정보
│   ├── .gitignore         # .env를 Git에서 제외
│   └── .dockerignore      # Dockerfile만 빌드 컨텍스트에 포함
└── checks/
    └── mlflow_smoke.py    # 시험 모델 생성·등록·재로딩·예측
```

## 1. DB 계정과 RustFS 쓰기 경로 준비

- **PostgreSQL** — 쓰기 주소 `192.168.0.231:5000`에서 전용 DB `mlflow`를 사용한다. 로그인 계정 `mlflow`가 이 DB를 소유하며, 최초 기동 시 MLflow가 테이블을 만든다.
- **RustFS** — 현재 키 이름은 `mlflow-trial`이다. `team5-shop-test`의 `rec/`(MLflow 모델 파일)와 `trials/`(시험 묶음)에 목록 조회·읽기·쓰기를 허용한다. 삭제는 `trials/.locks/rec_conversion.json`과 `trials/.locks/rec_recommendation.json`에 허용한다. 이 키로 `inputs/`의 목록 조회를 요청했을 때 HTTP 403을 확인했다.

## 2. PC 1에 파일 복사 및 설정

배포할 저장소 루트에서 `mlops/`를 PC 1로 복사한다. 아래는 Linux 또는 WSL에서 `rsync`로 전송하는 예시다. 이후 VM 명령은 `~/mlops`에 복사한 경우를 기준으로 한다.

```bash
rsync -a --exclude='.env' mlops/ infra-admin@192.168.0.233:~/mlops/
ssh infra-admin@192.168.0.233
```

PC 1에서 최초 배포 시 설정 양식을 복사한다. 재배포할 때는 기존 `.env`를 편집한다. [설정 양식](deploy/mlflow/.env.example) · [Compose 설정](deploy/mlflow/compose.yaml)

```bash
cd ~/mlops/deploy/mlflow
umask 077
cp -n .env.example .env
nano .env
```

| 서버의 `.env` 변수 | 현재 VM에서 넣을 값 |
|---|---|
| `MLFLOW_BACKEND_STORE_URI` | `postgresql+psycopg://mlflow:<URL 인코딩한 비밀번호>@192.168.0.231:5000/mlflow` |
| `MLFLOW_S3_ENDPOINT_URL` | `http://192.168.0.83:9000` |
| `MLFLOW_ARTIFACTS_DESTINATION` | `s3://team5-shop-test/rec/` |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | 위 RustFS 경로에 발급받은 키 |
| `AWS_DEFAULT_REGION` | RustFS에 설정된 리전. 양식의 기본값은 `us-east-1` |
| `MLFLOW_BIND_ADDRESS`, `MLFLOW_PORT` | 각각 `192.168.0.233`, `5000` |
| `MLFLOW_SERVER_ALLOWED_HOSTS` | `192.168.0.233:5000,localhost:5000,127.0.0.1:5000` |

양식은 기본적으로 로컬 접속용이다. 팀 PC에서 접속하려면 바인딩 주소와 허용 호스트를 위 값으로 설정한다. 실제 비밀번호와 키는 PC 1의 `.env`에 보관한다.

### 등록 워커에서 설정 불러오기

PC 1의 `infra-admin` 계정에는 워커용 설정이 `/home/infra-admin/.config/mlops/registration-worker.env`에 있다. 권한은 `0600`이다. PC 1에서 등록 워커를 실행할 셸에 다음과 같이 적용한다.

```bash
set -a
. "$HOME/.config/mlops/registration-worker.env"
set +a
```

| 워커 설정 | 현재 값 또는 용도 |
|---|---|
| `TRIAL_URI`, `MLFLOW_TRACKING_URI` | `http://192.168.0.233:5000` |
| `TEST_BUCKET` | `team5-shop-test` |
| `AWS_ENDPOINT_URL_S3`, `AWS_DEFAULT_REGION` | `http://192.168.0.83:9000`, `us-east-1` |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | `mlflow-trial` 키. 워커가 `trials/`에 직접 접근할 때 사용한다. |

다른 호스트나 계정에서 워커를 실행하면 위 항목을 그 워커의 비밀 설정에 배포한다. MLflow 서버의 PostgreSQL 비밀번호는 서버용 `.env`에만 둔다.

## 3. 서버 기동 및 팀 PC 접속 확인

PC 1의 `~/mlops/deploy/mlflow`에서 실행한다.

```bash
docker compose config --quiet
sudo docker compose up -d --build --wait
sudo docker compose ps
```

`mlflow`가 `healthy`가 되면 다른 팀 PC의 브라우저에서 `http://192.168.0.233:5000`을 열어 실험 화면이 보이는지 확인한다. 학습 환경과 Airflow 작업에는 `MLFLOW_TRACKING_URI=http://192.168.0.233:5000`을 전달한다. 모델 파일 업로드는 MLflow 서버가 자신의 RustFS 키로 처리한다.

## 4. 시험 모델 등록 및 파일 확인

검증 스크립트가 포함된 커밋을 체크아웃한 학습 환경에서 실행한다. Python 환경에는 `mlflow==3.18.0`, `pandas`, `scikit-learn`이 필요하다. **아래 명령의 시작 위치는 저장소 루트**다. 스크립트는 숫자 두 건으로 시험 모델을 직접 학습한다. [시험 등록 스크립트](checks/mlflow_smoke.py)

```bash
export MLFLOW_TRACKING_URI=http://192.168.0.233:5000
python mlops/checks/mlflow_smoke.py --code-version "$(git rev-parse HEAD)"
```

위 명령은 스크립트가 해당 커밋에 포함된 경우에 쓴다. 12월 1일 인프라 시험 당시에는 스크립트가 커밋 전이어서 `code_version`에 실행한 파일의 `sha256:1ca33acccfe303113eb65f354d05e487dba57d47844c0e67d2f1512eb794b331`을 기록했다.

| 확인할 곳 | 성공 기준 |
|---|---|
| 학습 환경 | `PASS models:/rec_infra_smoke/<버전>`과 `run_id`가 출력된다. 해당 버전을 다시 불러와 두 입력의 예측값을 확인한 결과다. |
| MLflow 모델 레지스트리 | `rec_infra_smoke`의 해당 버전에 `deploy_version`, `feature_version`, `dataset_version`, `train_cutoff_at`, `code_version` 태그가 있고 `candidate` 별칭이 그 버전을 가리킨다. |
| RustFS | MLflow에서 해당 버전의 원본 모델 ID를 확인한다. RustFS 콘솔에서 지정한 버킷의 `rec/` 아래 같은 모델 ID의 `MLmodel`과 모델 데이터 파일을 찾아, 등록 버전과 실제 객체 경로를 함께 기록한다. |

인프라 검증에는 `rec_infra_smoke`를 쓴다. 실제 학습 작업에서 등록할 이름은 추천 모델 `rec_recommendation`, 구매 전환 예측 모델 `rec_conversion`이다. [팀 용어집 10.5·11.6절](https://ohio-carlo-lip-associate.trycloudflare.com/team3/projects/81e08c8d-b01a-47e4-a7ab-8d97691bfccd/pages/5f784166-75f9-4731-bf83-4078c2cfd256/)

## 주소나 저장 경로가 바뀔 때

| 변경 사항 | 적용 방법 |
|---|---|
| PostgreSQL 또는 RustFS 주소·키 변경 | PC 1의 서버용 `.env`를 수정하고 `sudo docker compose up -d --wait`로 적용한다. RustFS 변경 시 직접 접근하는 워커의 설정도 갱신한다. |
| 버킷·접두 경로 변경 | RustFS 키 정책에 새 경로 권한을 적용한 뒤 서버의 `MLFLOW_ARTIFACTS_DESTINATION`과 해당 워커의 버킷·경로를 갱신한다. |
| MLflow를 다른 VM이나 포트로 이동 | 새 배포 위치에서 바인딩 주소·포트·허용 호스트를 맞춘다. 학습 환경·Airflow의 `MLFLOW_TRACKING_URI`와 등록 워커의 `TRIAL_URI`도 갱신한다. |

빈 DB나 새 버킷으로 이전하면서 과거 실험을 계속 사용하려면 PostgreSQL 메타데이터와 해당 모델 파일도 옮긴다. 이전 후에는 기존 등록 버전 하나를 다시 불러와 예측해 보고 새 시험 모델 등록도 확인한다.
