# 공용 재학습의 ML 작업

[자동 재학습 흐름도와 실행 기록](docs/AUTOMATIC_RETRAINING_FLOW.md)에서 공용 Airflow 작업 순서와 모델별 보류·유지·교체·되돌림 판정을 확인할 수 있다.

## 실행 환경과 재학습 절차

정기 재학습과 추천 성능 하락에 따른 재학습의 시작 조건, 입력 검사, 모델 교체 절차를 확인한다. **성능 하락 경로는 가상 자료로 시험했다. 이 경로에서 재생 중 학습을 시작한 실행 기록은 없다.**

| 확인 대상 | 코드 위치와 진입점 |
|---|---|
| 정기 요청과 입력 생성 | [재생 자동화](../../infra/srcs/kubernetes/airflow/dags/replay_automation.py)의 `close_day`와 `trigger_training` → [마감 선택](../../mlops/replay_training.py)의 `next_training` → [두 모델 입력 준비](cutoff_inputs.py)의 `prepare_cutoff_request` |
| 추천 성능 하락 | [판정 기준](targets.json)의 `T-DRIFT-01` → [성능 판정](performance_decline.py)의 `review_performance`. [시작 요청](performance_start.py)의 `prepare_decline_request`가 판정과 입력 검사를 맡는다. `submit_decline_request`를 호출해야 [전용 DAG](../../infra/srcs/kubernetes/airflow/dags/common_model_retraining.py)로 전달한다. |
| 공용 재학습과 교체 | [공용 DAG](../../mlops/retraining_dag.py)의 `shared_dag` → [모델별 작업](airflow_tasks.py)의 `add_model_tasks`. [판정 함수](steps.py)와 `PublishingWorker`가 담당하는 비교·게시·복구를 흐름도의 작업 ID와 대조한다. |

### 공용 환경에서 재학습을 실행하려면

저장소의 `infra/srcs/kubernetes/ci-cd/build/docker-bake.hcl`로 역할별 이미지를 구성한다. 실행할 커밋의 빌드 정의와 의존성 파일을 함께 사용한다. 아래 로컬 시험 명령은 배포 이미지 설치 절차를 대신하지 않는다.

| 역할 | 실행에 필요한 구성과 확인 위치 |
|---|---|
| 공통 기반 | `infra/srcs/support/compatibility/Dockerfile`의 `airflow` 단계와 같은 폴더의 `airflow/requirements.txt`를 사용한다. Ubuntu 24.04, Python 3.12, Java 21, `libgomp1`, Airflow 3.4.0, Spark 제공자와 PySpark 클라이언트가 포함된다. |
| DAG 제어와 재생 | `infra/srcs/kubernetes/airflow/Dockerfile.control`은 Kubernetes 실행기를, `Dockerfile.task`는 재생 시계·일 마감에 필요한 Redis, S3, Kubernetes 클라이언트와 SSH를 구성한다. |
| 구매·추천 워커 | `mlops/deploy/airflow/Dockerfile`을 거쳐 `infra/srcs/kubernetes/ci-cd/ml/Dockerfile`이 [학습 패키지](../conversion_model/requirements-training.txt)와 [등록 패키지](../requirements-trial-registry.txt), `pandas==2.2.3`, `pyarrow==26.0.1`을 설치한다. 모델 계산에는 NumPy·scikit-learn·LightGBM, 객체 저장소에는 `boto3`, 모델 등록에는 `mlflow-skinny`, PostgreSQL 연결에는 `psycopg[binary]`가 필요하다. |

이미 배포된 이미지에는 패키지를 따로 설치하지 않는다. 로컬에서 워커 이미지를 재현할 때는 전체 저장소의 깨끗한 체크아웃에서 Git, POSIX 셸, Docker Buildx Bake를 준비한다. `docker context show`로 로컬 Linux 엔진인지 확인한 후 저장소 루트에서 실행한다. 첫 명령은 구성을 출력하고 두 번째 명령은 로컬 이미지를 빌드한다.

```sh
sh infra/srcs/kubernetes/ci-cd/build/build.sh print "$(git rev-parse HEAD)" ml
sh infra/srcs/kubernetes/ci-cd/build/build.sh build "$(git rev-parse HEAD)" ml
```

워커 이미지 안에서 다음 명령으로 패키지 충돌과 모듈 로딩을 확인한다. `mlflow-skinny`의 모듈 이름은 `mlflow`다. 이 명령은 저장소 연결이나 학습을 시작하지 않는다.

```sh
python -m pip check
python -B -c "import airflow, boto3, botocore, lightgbm, mlflow, numpy, pandas, psycopg, pyarrow, sklearn; from ml.retraining import conversion_worker, recommendation_worker"
```

워커가 기존 품질 기록을 검사할 때는 [검사 기록 검증 함수](parquet_quality.py)의 `gate_audit`를 사용한다. 원본 Parquet에서 기록을 새로 만드는 `execute`는 별도 Spark 환경에서 실행한다. 이때는 `infra/srcs/support/compatibility/requirements.txt`의 `pyspark==4.2.0`과 `soda-sparkdf==4.31.0`이 필요하다. 해당 목록 전체를 ML 워커에 추가 설치하면 학습 패키지와 버전이 충돌한다.

실행 전에는 다음 항목을 담당 환경에서 확인한다.

1. 제어부와 워커의 실행 커밋, [판정 설정](targets.json) 해시, `MLO_TRAINING_WORKER` 연결을 확인한다. 마감별 자동 실행에서는 공용 품질 단계와 두 워커에 `ML_REQUIRE_CUTOFF_MANIFESTS=1`이 적용돼 있어야 한다.
2. 공통 요청에 `input_mode="cutoff_manifests"`를 지정한다. `input_manifests`의 두 모델 명세와 `input_check`의 검사 통과 기록은 워커가 읽을 수 있는 절대 경로와 원본 SHA-256이 일치해야 한다. 출력 경로 `ML_RETRAINING_OUTPUT_ROOT`의 쓰기 권한도 확인한다.
3. 객체 저장소(`MODEL_BUCKET`, `MODEL_PREFIX`), MLflow(`MLFLOW_TRACKING_URI`, `MLFLOW_EXPERIMENT_ID`), 관계표 DB와 버전 확인 API(`MODEL_VERSION_API`)의 연결 및 [교체 전 서비스 검수](docs/SERVICE_VALIDATION.md) 설정을 확인한다. 인증 정보는 배포 환경에서 주입한다.
4. 정기 요청은 `replay_automation`의 마감 처리를 거친다. 성능 하락은 [요청 준비와 제출](docs/PERFORMANCE_START.md)에 따라 승인된 요청만 `performance_decline_retraining`으로 보낸다. 실제 학습 시작은 같은 실행 ID의 `common_model_retraining` 작업 기록으로 확인한다.

### 새 환경에서 성능 판정과 재학습 요청 시험하기

아래 명령은 `ml/`, `mlops/`, `data-pipeline/`이 함께 있는 전체 저장소 기준이다. ML 폴더만 따로 보관했다면 같은 버전의 전체 저장소에서 실행한다. 시험에 쓰는 공용 입력 검사 함수는 `mlops/`에 있다.

Python 3.12를 준비하고 저장소 루트에서 사용하는 셸에 맞는 명령을 실행한다. 아래 명령은 새 가상 환경에 [구매 모델 의존성](../conversion_model/requirements-training.txt)과 입력 자료 처리 및 저장소 모의 시험에 필요한 패키지를 설치한다. `boto3`를 설치하면 `botocore`도 함께 설치된다. 기존 `.venv`를 보존하려면 아래 경로를 사용하지 않은 새 이름으로 통일한다.

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r ml/conversion_model/requirements-training.txt pandas==2.2.3 pyarrow==26.0.1 boto3==1.44.13
$env:PYTHONPATH = "data-pipeline"
.\.venv\Scripts\python.exe -B -X utf8 -m unittest -v ml.retraining.tests.test_performance_decline ml.retraining.tests.test_performance_start
```

**Linux 또는 macOS 셸**

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r ml/conversion_model/requirements-training.txt pandas==2.2.3 pyarrow==26.0.1 boto3==1.44.13
PYTHONPATH=data-pipeline .venv/bin/python -B -X utf8 -m unittest -v ml.retraining.tests.test_performance_decline ml.retraining.tests.test_performance_start
```

로컬 검수에서 [성능 판정](tests/test_performance_decline.py) 22건과 [요청 준비·전달](tests/test_performance_start.py) 17건이 모두 통과했다. 출력의 `Ran 39 tests`와 `OK`를 확인한다. 이 명령은 HTTP 응답을 모의하며 실제 Airflow 실행이나 학습·등록·게시를 하지 않는다. 판정별 시험 결과와 공용 작업 17개의 직접 선행 관계는 [흐름도와 대조표](docs/AUTOMATIC_RETRAINING_FLOW.md)에 정리했다.

## 공용 재학습 연결

저장 모델의 평가가 별도 코드로 완료된 뒤 기존 등록 경로를 이어갈 때는 [저장 추천 평가 결과의 등록 연결](docs/SAVED_RECOMMENDATION_REGISTRATION.md)을 따른다. 원 학습·평가·등록 실행의 코드 증빙을 구분하며 학습·평가를 다시 실행하지 않는다.

두 모델의 교체 기준안과 유지·탈락 대조 검수는 [모델 교체 판정안](MODEL_REPLACEMENT_CRITERIA.md)을 따른다. 미확정 기준은 실행 설정에 적용하지 않으며, 실제 리허설 결과와 구분한다.

이 문서는 공용 Airflow 3.4.0 공통 DAG에 연결할 구매·추천 재학습 절차를 설명한다. 연결 함수는 `airflow_tasks.add_model_tasks(model, request, audit, targets, worker, *, release_candidate=None, claim_cutoff=None)`다. 공통 DAG는 `PublishingWorker`로 ML 처리 작업을 감싸고 `release_candidate=worker.release_candidate`를 전달한다. `claim_cutoff`는 기본값으로 두어 실제 마감 기록을 사용한다. ML은 학습·평가·후보 등록과 서비스 사전검증을 제공하고, 게시·잠금·복구는 기존 인프라 구현을 사용한다.

교체 전 실제 서비스 입력 정의와 후보 묶음의 로딩·예측 검수는 [교체 전 서비스 검수 연결](docs/SERVICE_VALIDATION.md)을 따른다. `service_validation.py`는 기존 ML 워커에 검수 결과를 제공하며 현재 버전 게시·복구는 기존 인프라 구현을 사용한다.

저장 모델과 서비스 입력을 대조할 때는 추천 후보 순서와 피처 18개, 구매 입력 피처 6개를 확인한다. 후보 등록, 실제 서비스 검수, 전체 DAG 실행은 각각 별도로 확인한다.

## 모델과 순위 판정의 동시 게시

이미 등록된 후보·묶음과 완료된 실행의 결과 폴더를 덮어쓰지 않는다. 새 코드로 수행하는 교체 검수는 새 실행 ID·배포 버전·결과 폴더를 사용하며, 기존 실행의 원복 보호 기록은 유지한다.

추천 재학습의 등록 단계는 같은 후보의 규칙 순서·결합 방식 비교(`ranking` 평가)를 `T-RET-05`로 판정해 `serving-selection.json`을 만든다. 판정 근거와 당시 기준값은 `ranking-comparison.json`에 고정한다. 학습·평가를 다시 실행하거나 모델을 수정하지 않고 이미 검증한 평가 결과를 사용한다. 후보 전체의 교체 관문(`T-RET-08` 등)은 그대로 유지하므로 결합 방식으로 교체 관문을 통과한 뒤 규칙 순서로 게시하지 않는다. 현재 관문은 `T-RET-05`가 통과하지 않으면 기존 모델을 유지한다.

두 파일은 모델·정책·입력 스키마와 같은 추천 묶음에 넣고 manifest의 체크섬 목록으로 함께 게시한다. 선택 파일의 `comparison_sha256`는 동봉 비교 파일의 실제 SHA-256이며, 등록과 재로딩에서 판정을 다시 계산하고 모델·정책·상품 관계 테이블·배포 버전도 대조한다. 현재 버전 파일이 바뀌면 API는 이 묶음을 검증해 모델과 판정을 함께 교체한다. 새 묶음의 판정은 배포 ConfigMap이나 매번 바꾸는 환경변수에서 읽지 않는다.

저장 평가 등록 재개도 같은 등록 함수를 사용하므로 두 파일이 자동 생성된다. 이미 등록된 READY 후보나 객체 저장소의 불변 파일을 덮어쓰는 이관은 하지 않는다. 새 형식의 실제 교체 확인은 새 코드로 실행한 정상 재학습의 아직 등록되지 않은 배포 버전에서 수행한다. 과거 네 파일 형식의 묶음은 검수·복구용으로 계속 읽을 수 있지만 자동 재학습 등록은 두 판정 파일이 없으면 중단한다.

## 입력과 실행

- 공통 DAG에 `max_active_runs=1`을 설정한다. 정기 실행은 재생 시각 기준 기본 168시간, 시연 6시간이다. 트리거 중복 제거와 두 모델에 걸친 실행 잠금은 공통 DAG에서 맡는다. [성능 하락에 따른 요청 준비](docs/PERFORMANCE_START.md)는 정기 실행과 구분한다.
- `run_id`는 카드의 실행 ID 규칙대로 영문·숫자·밑줄·하이픈만 허용한다. 두 모델 모두 입력 준비 전에 검사한다. 공통 DAG는 Airflow 실행 번호와 요청의 `run_id`가 같은지도 확인한다.
- 일반 Delta 재생의 `request`에 `run_id, model, mode, current_version, sample_version, snapshot_id, delta_versions, cutoff_utc`를 담는다. 고정 공식 Parquet의 명시적인 demo 품질 계약은 아래 공통 요청과 모델별 고정 공식 입력 연결 절과 [공식 입력 준비](docs/FROZEN_INPUT_PREPARATION.md)를 따른다. 구매·추천 처리 작업에는 학습 소스의 전체 Git 커밋을 `code_version`으로 전달하거나 처리 작업 이미지 빌드에서 기록한 `ML_TRAINING_GIT_COMMIT`을 제공한다. 두 값이 있으면 같아야 한다. 시작 단계에서 커밋을 고정하고 학습·비교에서도 확인한다. 누락, 짧은 해시 또는 불일치 시 중단한다. 직전 실행이 있으면 그 실행에서 확인한 `previous_cutoff_utc`도 전달한다. 이 값은 주기 검사에 사용하며, 처리 작업이 이전 실행을 자동 조회하지 않는다. 각 처리 작업은 시작 시 고정한 입력 표 버전과 공용 2%를 읽는다.
- `data-pipeline/data09/events_contract.yaml`에는 필수 검사 10개가 정의돼 있다. 같은 폴더의 `quality_gate.py`가 실제 검사명 집합과 수행 건수, 통과·실패 합계를 계약과 대조한다. 수행 건수가 10이어도 필수 검사 하나가 빠지고 다른 검사가 중복되면 `missing_check`로 기록하고 하위 실행을 차단한다.
- ML 첫 태스크는 품질 감사 결과인 `audit`에서 `status=pass`, `downstream_allowed=true`, `evaluated_checks`가 1 이상, `passed_checks`가 수행 건수와 동일, `failed_checks=0`인지 검사한다. 공통 DAG는 같은 `run_id`·`snapshot_id`·시도의 감사 행을 읽어 전달한다. 감사 행의 `delta_versions`는 실제 검사한 표 이름과 0 이상 정수 버전의 매핑이다. 예를 들어 `{"silver_behavior": 0}`은 정제 행동 표의 버전 0을 뜻한다. 감사와 학습 요청의 표·버전이 전부 일치해야 진행한다. 단일 `delta_version`만 제공되거나 매핑이 누락되면 ML은 어떤 입력이 잘못됐는지 표시하고 중단한다.
- 감사를 거쳐 파일로 내보낸 원천 Delta 표와 각 버전을 확인한 뒤 공통 DAG에서 넘긴 감사 행과 대조한다. 추천 입력 어댑터는 Delta를 직접 열지 않고 해시가 고정된 행동·요청 Parquet 또는 JSONL과 명세를 읽는다. 정제 행동 외에 세션 피처 이력(`gold_session_feature`) 등 다른 Delta 표로 내보내기를 만들었으면 감사 대상에 포함할지 확인한다. 구매 단독 시험도 파일 내보내기를 사용하며 실제 정답표 연결은 공통 DAG에서 검증한다.
- 학습·조기종료·교체 판정 구간은 `2019-12-01 00:00 UTC`를 넘을 수 없다. 종료 시각은 제외하므로 12/01 정각 종료는 허용하지만 정각의 행동·정답은 포함하지 않는다. 12월 최종 평가 자료를 재학습이나 후보 선택에 넣으면 중단한다.
- `steps.load_targets()`는 공통 판정 설정 `targets.json`을 읽는다. 승인한 새 JSON 경로도 받을 수 있다. T-RET-08의 최소 NDCG@10 개선 폭과 보조 지표 악화 허용 폭은 각각 0이다. 기존 NDCG 차이 신뢰구간 하한은 여전히 0보다 커야 한다. 값이 누락된 별도 설정은 등록·교체를 보류한다. 상세 조건과 교체 전 검수는 [서비스 검수 연결](docs/SERVICE_VALIDATION.md)을 따른다.

`prepare`는 입력 검증 후 CF 생성·학습 전에 `claim_training_cutoff`를 호출한다. 기존 `MODEL_BUCKET`, `MODEL_PREFIX`와 `ml.trial_registry.put_once`를 사용해 `<prefix>/<model>/training-cutoffs/<정규화한 UTC 마감>.json`에 고정 요청·선정 근거를 기록한다. 같은 마감의 새 실행이나 바뀐 입력은 차단하며, 같은 실행·동일 입력의 재시도는 기존 기록을 사용한다. 기록은 자동 삭제하지 않는다. 완료 후보의 재사용은 기존 파일 검수에 따르며, 같은 실행의 동시 학습과 학습 도중 중단의 재개는 공통 DAG의 직렬 실행·후보 검수에 의존한다. 별도 잠금·DB 표·상태 폴더는 추가하지 않는다.

### 월말 일 배치 이후 연속 세 마감

[시연용 입력 생성 함수](scheduled_replay.py)는 2019년 11월 27일 00·06·12시 UTC 마감에만 사용한다. 일반 정기 실행, 성능 하락 요청, 예약 재전송 경로에서는 이 조건을 적용하지 않는다.

```python
from ml.retraining.scheduled_replay import generate_demo_incoming

refs = generate_demo_incoming(client, schedule, cutoff_utc, s3, plan_for)
```

호출 위치는 공용 스케줄러가 앞선 실행의 성공을 확인한 뒤 새 마감의 `prepare_due`를 부르기 직전이다. 이미 예약된 실행의 재전송은 기존 처리기를 따른다. 새 마감에서 `None`이 반환되면 이번 요청을 보내지 않는다. 파일 두 개를 반환하면 기존 `prepare_due`가 양쪽 입력을 확인한다. 이 함수는 공유 상태를 읽고 지정한 ML 입력만 저장한다. 배포·호출 등록, 잠금, 예약, 학습 실행, 교체·복구를 수행하지 않는다.

- `client`와 `schedule`은 공용 재생의 Redis 연결과 일정이다. 재생 시계, 12월 1일 00시 UTC의 일 배치 완료 기록, 관심·인기·품질 결과와 같은 경계의 재개 확인을 대조한다. 앞 마감의 예약이 성공으로 확인되지 않았거나 해당 마감이 이미 예약됐으면 새 입력을 생성하지 않는다.
- `plan_for(replay_run_id, cutoff_utc, live)`는 호출 측이 해당 실행의 확정된 원천과 설정을 돌려주는 함수다. 반환값은 아래 `plan`에서 직전 마감과 두 모델의 기준 버전·평가 구간을 생략할 수 있다. 이 값은 실행 직전 정보로 채우며, 이미 전달된 값이 다르면 거절한다. `live`는 모델별 서비스 버전, 묶음 경로와 해시, 구매 모델 해시·보정값 또는 추천 관계표 버전·순위 모델 해시다. 원본이나 감사가 없으면 과거 재생으로 채우지 않는다.
- 서비스의 버전 응답과 게시 파일, 실제 묶음의 해시를 대조한다. 두 모델의 기준 파일·검증 자료와 추천 관계표 버전이 현재 서비스와 일치해야 한다. 저장 직전 일정과 두 모델을 다시 조회한다. 중간에 상태가 바뀌면 이번 입력을 게시하지 않는다.
- 학습 스냅샷의 종료 경계는 해당 마감과 같다. 기본 모드에서 월말 평가 스냅샷은 같은 재생 ID·표본·표 버전으로 분리한다. 11월 27일 00·06·12시 UTC 정기 마감에서는 마감 6시간 뒤부터 구매 72시간, 추천 18시간을 평가한다. 종료 시각은 포함하지 않는다. 마감 간격은 6시간으로 유지한다.
- [두 재생의 입력 구분](replay_sources.py)은 위 세 정기 시연 마감에서만 사용한다. 자료 목록의 `replay_run_id`는 신규 평가 재생, 선택 항목인 `training_replay_run_id`는 지정된 이전 학습 재생이다. 신규 평가 재생의 시작은 11월 26일 23시 50분 UTC다. 각 마감의 `run_id`는 이번 학습 실행이다. 이전 재생의 학습 스냅샷과 이번 실행에 대응하는 정식 품질 감사가 필요하다. 평가 스냅샷의 품질 감사는 신규 재생 기준이다. 두 재생은 동일한 공식 2% 사용자 목록을 쓰며 스냅샷 ID와 Delta 버전은 출처별로 검증한다. 분리 항목을 생략하면 기존 단일 재생 검사를 적용한다.
- 마감 시각을 두 자리 UTC로 쓴 `HH/purchase/`와 `HH/recommendation/HH-events.parquet`, `HH-requests.review.jsonl`에는 이전 재생의 학습·검증 자료를 둔다. 마감 전 마지막 6일은 검증 구간이다. 구매 평가는 `evaluation/`에서, 추천 평가는 같은 추천 폴더의 `HH-evaluation-events.parquet`와 `HH-evaluation-requests.review.jsonl`에서 읽는다. 행동과 요청에 원래 재생 ID가 있어야 한다. 각 요청의 `visible_event_count`는 해당 재생 이력의 순번을 따른다. `interest_batches`와 `evaluation_interest_batches`도 나누고 원본 파일은 모두 `verified_hashes`로 고정한다. 출처나 시각, 해시가 맞지 않으면 입력을 승인하지 않는다.

| 학습 마감 UTC | 구매 평가 UTC | 추천 평가 UTC |
|---|---|---|
| 11/27 00시 | 11/27 06시부터 11/30 06시까지 | 11/27 06시부터 12시까지 |
| 11/27 06시 | 11/27 12시부터 11/30 12시까지 | 11/27 12시부터 18시까지 |
| 11/27 12시 | 11/27 18시부터 11/30 18시까지 | 11/27 18시부터 11/28 00시까지 |

실제 호출에는 공용 재생 환경의 기존 Redis·저장소 연결, 모델 저장소와 서비스 조회 설정, 입력 원천 공급이 필요하다. 기존 워커 의존성을 사용하며 별도 패키지는 추가하지 않는다. 시연 전 첫 마감 단독 검사는 별도 격리 실행에서 수행한다. 이 함수는 시연 전 실행을 위해 일 배치 완료 검사를 생략하지 않는다.

### 재생 자료 연결과 첫 마감 기록 검토

[ReplayMaterials](replay_materials.py)는 기존 인계 폴더에서 마감에 맞는 파일을 선택하는 `plan_for` 구현이다. 공용 작업자가 확인한 원본 폴더, 그 폴더 기준의 상대 경로별 SHA-256 사전, 해당 재생의 확정 설정을 넘긴다. 검사할 파일에서 신뢰 기준 해시를 새로 계산하지 않는다.

```python
from ml.retraining.replay_materials import ReplayMaterials
from ml.retraining.scheduled_replay import generate_demo_incoming

plan_for = ReplayMaterials(export_root, verified_hashes, settings)
refs = generate_demo_incoming(client, schedule, cutoff_utc, s3, plan_for)
```

- `settings`의 `replay_run_id`는 신규 재생 ID다. `cutoffs`는 UTC 마감 문자열을 키로 한다. 각 항목은 해당 품질 감사의 `run_id`와 `audit_attempt`, 구매 `training`, 추천 `selection`·`validation_start_utc`·`interest_batches`·`candidate_relation_ready_at_utc`, 관계표 버전별 `relations` 준비 및 데이터 시각, 모델별 `publication`과 `baselines`를 담는다. 관계표 버전이 같아도 준비 시각은 마감별로 읽는다. 오프라인 가정은 `offline_assumption`으로 구분하고 실제 공개 시각으로 대체하지 않는다.
- `baselines[model][bundle_sha256]`에 해당 서비스의 `version`과 `service_validation`을 둔다. 추천에는 `retriever_version`, `mode`, `ready_at_utc`가 필요하다. 구매 보정 파일이 있으면 `calibration`에 인계 폴더 기준 상대 경로를 명시한다. 모델 폴더를 바꿀 때는 `folder`에 해당 상대 경로를 지정한다. 서비스 전환 후 새 묶음의 증빙이 없으면 중단한다.
- 마감별 `HH/purchase/`와 월말 `evaluation/`에서 각각 `snapshot/`의 원본 네 파일, `team_labels.parquet`, `confirmations.jsonl`을 사용한다. 월말 감사는 `evaluation/quality-audit.json`이다. 학습 감사는 기존 `load_audit`로 조회한다. 추천 입력은 `HH/recommendation/HH-events.parquet`, `HH/recommendation/HH-requests.review.jsonl`이다. 표본은 `sample/manifest.json`, 기준 모델은 `baselines/`, 관계표는 `relations/<version>/neighbors.json`에서 읽는다.
- 워커 이미지의 `ML_TRAINING_GIT_COMMIT`을 신규 요청의 모델별 코드 버전에 고정한다. 기존 명세는 변경하지 않는다. 이 공급 함수는 원천 행동, 정답, 추천 요청, 품질 감사나 서비스 검증 자료를 만들지 않는다. 확정 자료와 설정을 전달하는 운영 경로, 공용 예약 처리는 호출 측에서 연결한다.

### 월말 추천 요청 자동 생성

12월 1일 00시 UTC 일 배치 완료와 같은 재생의 월말 정답 확정을 확인한다.
데이터 처리기가 실제 성공 요청을 수집해 `requests.jsonl`을 만들면 그 경로를 사용한다.
세션 정답이 확정되고 늦은 행동이 없는 요청만 분리한다.
행동 이력으로 요청을 재구성하는 경우에만 세 마감 분리 및 내보내기 전에
[생성기](replay_requests.py)를 한 번 호출한다. 실제 요청 수집 실패를 재구성본으로 자동 대체하지 않는다.
기존 ML 작업 환경에서 저장소 루트와 `data-pipeline`을 모듈 경로에 넣고,
기존 `ML_RETRAINING_OUTPUT_ROOT` 기준의 허용 경로에서 실행한다. 기존 추천 처리기의
NumPy·LightGBM·psutil과 Parquet 입력 시 PyArrow가 필요하다. 모델 학습이나 API 호출은 하지 않는다.

```sh
python -m ml.retraining.replay_requests --manifest "$MANIFEST" --sha256 "$MANIFEST_SHA256" \
  --replay-run-id "$REPLAY_RUN_ID" --output "$NEW_POOL_DIR"
```

명세 JSON은 다음 항목을 가진다. 경로 참조는 절대 경로 `path`와 원본 `sha256`의 쌍이다.

| 항목 | 내용 |
|---|---|
| `replay_run_id`, `snapshot_id` | 이번 재생과 월말 확정 스냅샷 ID |
| `snapshot`, `sample_manifest` | 11월 1일부터 12월 1일 직전까지 이력을 포함한 월말 메타데이터와 공식 2% 표본 명세 참조. 입력은 `sequence-input-v1`, 정답은 `purchase-label-v3` |
| `events` | 기존 추천 판독기 형식의 정제 행동 Parquet 또는 JSONL 참조. 10월 이전 이력용 표본과 11월 행동을 시간·원본 순으로 연결한 파일을 세 마감에 같은 순서로 제공한다. 10월은 문맥에만 사용한다. |
| `sessions`, `purchases` | 같은 실행의 세션 확정 표와 구매 이벤트 표 참조. 각각 세션 ID·사용자·시작·마지막 행동·확정 시각·건수·지각·구매 판정, 세션 ID·사용자·이벤트 ID·구매 시각을 대조한다. |
| `neighbors`, `relation_ready_at_utc`, `purchase_exclusion_days` | 이력용 관계표 참조, 해당 표가 사용 가능해진 UTC 시각, 구매 제외 기간 30일. 판정 시 비교할 관계표는 각 마감의 실제 서비스 버전으로 별도 연결한다. |

원천 행동만 있거나 이전 재생의 확정 표만 있으면 새 실행으로 변환하지 않는다. 호출 측은 같은 실행의
정제 이력과 처리 완료 경계를 제공한다. [요청 선별](request_pool.py)은 팀 `query_plan`을 사용한다.
확정 세션의 첫 조회·장바구니 이후 60초 이상 지난 조회 또는 장바구니를 최대 세 건까지 선택한다.
실제 구매 여부로 요청을 뽑지 않는다. 정답은 같은 세션에서 요청 뒤 구매한 상품 중 해당 시점까지
알려진 상품으로 제한하고, 현재 조회 상품과 최근 30일 내 구매 상품을 제외한다.

출력은 `requests.review.jsonl`과 입력 지문·건수·출력 지문을 담은 `receipt.json`이다.
동일 명세의 재호출은 원본과 결과의 해시를 다시 확인하며 충돌하면 중단한다.
재구성 경로에서는 늦음 제외 방문과 월말 미확정 방문을 건너뛴다. 확정 표시와 늦음 표시가 모순되면 중단한다.
재구성 결과를 같은 재생의 데이터 분리기에 연결할 때는 해시를 확인한 원본을 `reviewed.jsonl`로 제공한다.
입력 폴더에 `requests.jsonl`과 `reviewed.jsonl`이 함께 있거나 둘 다 없으면 중단한다.

| 11월 27일 학습 마감 (UTC) | 추천 평가 시작 (포함) | 추천 평가 종료 (제외) |
| --- | --- | --- |
| 00시 | 11월 27일 06시 | 11월 28일 00시 |
| 06시 | 11월 27일 12시 | 11월 28일 06시 |
| 12시 | 11월 27일 18시 | 11월 28일 12시 |

요청과 정답 확정이 모두 해당 구간 안에 있어야 한다. 세 구간은 일부 겹치므로 건수를 합산하지 않는다.
재학습 최소 간격을 정하는 `T-RET-07.demo_replay_hours`는 6시간 그대로 둔다.
이전 12시간 명세와 검사 기록은 보존하고, 18시간으로 다시 분리한 입력은 별도 경로에서 해시와 명세를 새로 검사한다.
각 구간의 구매 정답 보유 요청 100건 기준은 기존 입력 검사에서 유지한다.
공용 실행기에서의 호출과 데이터 분리·내보내기는 별도 연결이 필요하다.

### 첫 마감 검토

첫 마감에 한해 공용 입력 검사를 통과한 `inputs/request.json`을 다음과 같이 검토한다. 호출 환경은 기존 ML 작업 이미지, 읽기 전용 원본 및 모델 저장소 조회 권한과 임시 저장 공간을 사용한다. 추가 패키지는 필요 없다.

```python
from ml.retraining.replay_review import review_first_cutoff

review = review_first_cutoff(prepared_request, s3, schedule)
```

[첫 마감 검토 함수](replay_review.py)는 공용 일정과 요청을 대조하고 기존 품질 검사와 두 워커의 입력 선정을 임시 공간에서 재검증한다. 계산 시간이 들 수 있어 이전 형식의 마감 기록을 확인해야 할 때만 사용한다. 모델별 결과는 `review["models"]`에 있다.

- `new`는 원 기록 없음, `scoped`는 재생별 형식, `review_required`는 이전 형식의 별도 승인 필요, `approved`는 승인 원문 일치다. 이미 해당 재생이 점유한 마감, 접근 거부, 승인 불일치는 중단한다.
- 이전 형식에서 반환하는 `prepared`는 아래 기존 검토 도구에 넣는 전체 요청과 선정 결과다. 원본은 제한된 검수 공간에만 보관한다. `review_sha256`을 기존 도구의 미리보기와 대조한다. `ready`는 이전 마감 연결에 한정하며 학습 승인이나 자동 시작을 의미하지 않는다. 이 검토는 등록, 마감 점유, 승인 게시, 모델 변경을 수행하지 않는다.

#### 첫 마감 사전 승인과 입력 선정 자동 검사

이전 재생으로 학습하고 새 재생으로 평가하는 시연에서는 첫 마감의 구매·추천 기록을 재생 전에 함께 승인한다.
ML 정책 최상위 `first_cutoff_claims`에 아래 네 항목을 넣고 정책과 체크섬을 고정한다.

- `replay_run_id`는 새 평가 재생 ID, `run_id`는 해당 재생의 첫 학습 실행 ID다.
- `cutoff_utc`는 첫 마감 시각이다. UTC 초 단위로 쓰고 끝에 `Z`를 붙인다.
- `sha256`은 `conversion_model`과 `rec_model` 각각의 기존 학습 마감 객체 원문을 소문자 SHA-256으로 기록한 사전이다.

재생 시작 전에 별도 승인 담당자가 [미리보기](replay_review.py)로 원본 두 개와 대상 경로, ID를 대조한다.

```python
from ml.retraining.replay_review import preapproval_plan

preview = preapproval_plan(policy["first_cutoff_claims"], s3)
```

게시 권한과 승인을 받은 경우에만 별도 절차로 `publish_preapproval(pins, s3, reviewed_sha256)`을 호출한다.
`pins`는 위 정책 항목이고 마지막 인수는 검토한 미리보기의 `review_sha256`이다. 정책이나 검토 해시만으로 승인되지 않는다.
두 모델을 묶은 `legacy-replay-pair-v1` 기록은
`<MODEL_PREFIX>/legacy-replay-preapprovals/<replay_run_id>/<정규화한 UTC 마감>.json`에 한 번만 저장한다.
실행 경로에는 이 기록을 읽는 권한만 부여하고, 아래 모델별 연결 기록에는 조건부 쓰기와 읽기를 허용한다.

재생 중 [첫 마감 생성 함수](scheduled_replay.py)는 사전 승인과 원본을 대조한 뒤 공용 입력 검사, 품질 감사 및
실제 워커의 두 입력 선정 결과를 모두 확인한다. 두 모델 모두 일치할 때만 각 요청과 선정 결과를 묶은 해시를
기존 워커가 읽는 `legacy-replay-approval-v1` 형식으로 자동 기록하고 다시 읽어 확인한다.
실행 중 수동 승인 단계는 없다. 필수 설정·승인 누락, 원본 변경, 선정 불일치, 권한 오류가 있으면 예약 전에 중단한다.
일부만 기록된 경우 같은 입력으로 재검사해 일치하는 기록만 재사용한다. 기존 기록을 덮어쓰지 않는다.
이후 마감에는 첫 승인을 전달하지 않는다. 공용 예약 검사와 학습 직전 점유 검사는 유지한다.

### 마감별 자료 통합과 서비스 모델 갱신

[ReplayCatalog](replay_catalog.py)는 재생별 전용 폴더에서 데이터 담당의 내보내기 목록과 ML 기준 설정을 합친다. 마감마다 일 배치·재개·이전 실행 확인이 끝난 뒤 ML 작업자에서 호출한다. 호출자가 신뢰하는 경로에서 받은 두 입력은 각각 절대 경로 `path`와 원본의 `sha256`으로 고정한다. 요청 본문에서 경로나 인증 정보를 받지 않는다.

```python
from ml.retraining.replay_catalog import ReplayCatalog, published_plan
from ml.retraining.scheduled_replay import generate_demo_incoming

plan_for = ReplayCatalog(export_root, data_ref, policy_ref, s3)
refs = generate_demo_incoming(client, schedule, cutoff_utc, s3, plan_for)
```

입력 규격은 다음과 같다.

- 두 목록의 `replay_run_id`는 같아야 한다. 각 `verified_hashes`는 내보내기 폴더 기준의 상대 경로와 원본 SHA-256 사전이다. 파일 경로 중복, 다른 재생, 누락, 해시 변경을 거부한다. 아직 데이터 목록이 없으면 `data_ref=None`을 전달하고 다음 주기에 다시 확인한다.
- 데이터 목록에는 위의 표본·학습·월말 평가 원본과 `cutoffs`가 필요하다. 키는 UTC 마감 문자열이다. 값은 학습 감사의 `run_id`, 양의 정수 `audit_attempt`, 공개 시각이 확인된 `interest_batches`다.
- 재생 시작 전에 고정하는 ML 설정에는 비교 모델 세 파일(`baselines/lightgbm/lightgbm.txt`, `baselines/lightgbm/preprocessor.json`, `baselines/cart/rates.json`)과 과거·초기 관계표, 마감별 실측 검증 입력의 해시를 넣는다. `relations`는 관계표 버전별 `data_cutoff_utc`와 `ready_at_utc`를 담는다. 초기 추천 모델의 `ready_at_utc`를 지정한다. 기존 모델에 순위 선택 파일이 없는 경우에만 확인된 `initial_mode`가 필요하다.
- ML 설정의 `publication`에 두 모델의 첫 게시 버전과 피처 버전, 추천 정책을 지정한다. 세 번 사용할 연속 번호는 사전에 확보한다. `cutoffs`의 각 값에는 모델별 검증 입력 상대 경로인 `probes`와 `candidate_relation_ready_at_utc`가 필요하다. 오프라인 시각 가정이 있으면 `offline_assumption`에 명시한다. 초기 관계표와 모델의 가용 시각이 마감마다 다르면 해당 마감의 `relations`와 `ready_at_utc`로 지정한다. 기존 검증 입력의 실행 ID, 피처, 재생 요청을 바꿔 쓰지 않는다.
- 구매 학습은 공식 2% 스냅샷 시작부터 마감 6일 전까지, 검증은 그때부터 마감 직전까지다. 추천은 기존 작업자의 순차 복원과 순위 학습 가능 집단 판정을 거쳐 마지막 행동 시각을 계산한다. 실제 학습과 평가는 수행하지 않는다.
- 매 마감에 API의 서비스 버전·묶음 SHA-256과 게시 원본을 대조한다. 추천 API가 관계표 버전을 생략하면 해시가 맞는 묶음과 게시 설정에서 확인한다. 제공된 값이 다르면 거부한다. 새 추천 관계표는 이전 실행의 내보내기와 게시된 관계표의 버전·마감·CSV 해시 및 DB 준비 상태를 확인한다. 모델 유지와 되돌림에서도 실제 서비스 버전을 다시 조회한다. 구매 보정과 추천 순위 방식은 선택한 묶음을 따른다.
- 모델을 다시 읽어 구매 6개·추천 18개 피처의 검증 입력으로 점수와 건수를 기록한다. 이는 모델 로딩과 입력 정합성 증빙이다. 교체 후 실제 API의 정상 응답은 기존 서비스 검사에서 확인한다.

통합 목록은 `export_root`, `verified_hashes`, `settings` 세 항목을 담는다. [handoff_paths](replay_handoff.py)가 반환하는 다음 두 경로를 한 번 지정한다. 해시 파일을 사용할 때 고정 해시 변수 `ML_REPLAY_MATERIALS_SHA256`은 설정하지 않는다.

```text
ML_REPLAY_MATERIALS_PATH=<export_root>/_ml/<replay_run_id>/00/materials.json
ML_REPLAY_MATERIALS_SHA256_PATH=<export_root>/_ml/<replay_run_id>/00/materials.json.sha256
```

- 쓰기 권한이 있는 ML 작업자에서 마감마다 `plan_for.refresh(client, schedule, cutoff_utc)`를 먼저 호출한다. 공용 자동화의 목록 조회만으로는 파일이 생성되지 않는다. 기존 예약의 재전송에는 생성기를 호출하지 않는다.
- 작업자는 준비된 JSON과 소문자 SHA-256 64자 및 LF 하나를 담은 파일을 같은 임시 폴더에 쓴 뒤 폴더를 한 번에 공개한다. 이전 마감의 목록은 보존한다. `published_plan(export_root)`로 공개한 마감을 재검수할 수 있다.
- 원천 폴더는 읽기 전용이다. 초기 관계표와 기존 공개 목록의 관계표는 원래의 `relations/<버전>/neighbors.json`에 둔다. 교체로 추가된 관계표는 학습 결과와 게시 묶음을 검증한 뒤 쓰기 가능한 `_ml/relations/<버전>/neighbors.json`에만 저장한다. 마감별 체크섬 목록에서 같은 버전의 경로가 둘 다 지정되거나 모두 빠지면 중단한다. 파일이 하나 더 있더라도 목록에 없는 파일로 대신하지 않는다.
- 공용 조회는 두 경로의 `00` 또는 `HH`를 UTC 마감에 맞게 `00`, `06`, `12`로 함께 선택한다. 해당 마감 자료가 없으면 기다리고, 이전 목록으로 대신하지 않는다. 체크섬 오류나 알려진 버전의 해시 변경은 검사를 중단한다.
- 교체·유지·되돌림 뒤에는 다음 마감에서 실제 서비스 중인 버전과 묶음, 관계표를 다시 확인한다. 새 모델 자료가 준비되기 전에 이전 마감의 입력을 복사하지 않는다.

작업자는 기존 ML 학습 이미지의 데이터·추천 처리 패키지와 객체 저장소 읽기, 모델 정보 조회, 추천 관계표 읽기 권한, 전용 폴더 쓰기 및 같은 파일시스템의 하드 링크 지원이 필요하다. 모델 로딩과 전체 행동 복원은 제어부에서 실행하지 않는다. 예약, 실행 순서, 이미지와 경로 연결은 공용 호출부에서 담당한다.

### 정기 마감의 입력 파일 생성

정기 호출자가 마감과 두 모델의 원천 자료를 확정한 뒤 [generate_incoming](scheduled_inputs.py)을 호출한다. 이 함수는 기존 `prepare_due`가 읽는 파일 두 개를 만든다. 기존 파일을 직접 준비하는 경로와 성능 하락 요청의 호출 방식은 유지한다. 모듈을 설치하는 것만으로 정기 호출이 시작되지는 않는다.

```python
from ml.retraining.scheduled_inputs import generate_incoming

refs = generate_incoming(replay_run_id, cutoff_utc, plan, s3, bucket)
```

- `replay_run_id`와 `cutoff_utc`는 선택된 재생 ID와 UTC 마감이다. `plan`에는 해당 마감의 감사에 기록된 학습 `run_id`, 양의 정수 `audit_attempt`, 직전 마감 `previous_cutoff_utc`(첫 마감은 `None`), `conversion_model`, `rec_model`을 넣는다.
- 두 모델 항목에는 아래의 모델별 원천 필드와 `current_version`, `evaluation_period_utc`를 함께 넣는다. `code_version`은 선택 사항이다. 원천 필드와 같은 위치에 두며, 요청·감사 행·추천 바인딩을 미리 넣지 않는다. 게시 후보 버전과 실제 서비스 검증 참조는 해당 실행에 맞춰 확정해야 한다. 다음 마감은 직전 실행의 판정이 끝난 뒤 기준 모델과 관계표를 다시 확인한다.
- 마감별 구매 스냅샷에서 표본 버전·스냅샷 ID·Delta 버전을 읽는다. 원본 해시와 확정 정답 참조, 추천 선택 근거, 공용 품질 감사, 평가 기간을 대조한다. 평가용 스냅샷을 분리하면 학습 자료는 마감에서 끝나고 평가 자료는 같은 재생과 표본이어야 한다. 다른 재생의 월말 자료를 자동으로 대체하지 않는다.
- `ML_RETRAINING_OUTPUT_ROOT/<run_id>/incoming/`에 `sources.json`을 먼저 고정하고 `common-request.json`을 마지막에 저장한다. 반환값은 두 파일명별 `path`와 `sha256`이다. 같은 파일 쌍만 재사용한다. 한 파일만 남았거나 기존 내용이 다르면 중단하고 원인을 확인한다. 기존 검사 결과를 지우지 않는다.
- 호출자는 마감별로 생성을 직렬화해야 한다. 생성 후 기존 `prepare_due`가 공용 감사와 두 모델의 입력을 다시 확인하고 검사 기록을 만든다. 생성 함수는 원천 자료를 생산하거나 공용 실행을 예약하지 않는다. 생성 성공만으로 학습을 허용하지 않는다.

### 자동 요청의 마감별 명세

자동 요청은 공통 요청 최상위에 `input_mode="cutoff_manifests"`, `input_manifests`, `input_check`를 함께 넣는다. `input_manifests`의 `conversion_model`과 `rec_model`, 그리고 `input_check`는 각각 절대 경로 `path`와 파일 원본 바이트의 소문자 `sha256`을 가진다. `models` 안에는 기존 모델별 설정만 넣는다. 세 키 중 일부만 있거나 값이 틀리면 거부한다. 세 키가 모두 없을 때는 다음 설정으로 처리한다.

- 마감별 자동 실행 환경에서는 공용 품질 단계와 두 워커에 `ML_REQUIRE_CUTOFF_MANIFESTS=1`을 적용한다. 세 키가 모두 빠져도 고정 명세를 읽지 않고 중단한다. 마감마다 이 설정을 변경하지 않는다.
- 미설정 또는 `0`이면 세 키가 모두 없는 기존 고정 요청만 종전 경로를 사용한다. 그 밖의 설정값은 오류다. 기존 고정 요청의 재실행과 마감별 자동 요청의 실행 환경을 구분한다.

자동 요청의 기존 `audit_attempt`는 1 이상의 정수여야 한다. 공용 감사 행의 `attempt`, 구매 명세의 요청과 감사 행, 두 모델의 입력 검사 기록에 같은 시도가 남아야 한다. 추천 명세의 기존 `binding` 형식은 유지한다. 입력 준비 중 한쪽이 실패하면 양쪽의 학습을 시작하지 않는다. 같은 실행을 재시도할 때 이미 기록된 쪽은 동일한 입력일 때만 재사용한다. 실제 두 마감의 요청 발행과 배포 환경 검증은 별도로 확인한다.

1. 데이터 담당이 제공한 해당 재생의 원본·표본·정답과 실제 품질 검사 결과가 있어야 한다. 추천 명세의 `binding`과 구매 명세의 `request`는 재생 ID·스냅샷·표 버전·표본 버전·UTC 마감과 일치해야 한다. 구매의 `worker_inputs`는 스냅샷 경로와 표본·정답 참조를 지정한다.
2. 자동 요청 생성 측에서 `ml.retraining.cutoff_inputs.prepare_cutoff_request(request, sources, s3, bucket)`을 호출한다. 입력 명세를 붙이기 전의 공통 요청과 해당 마감의 자료를 넘긴다. ML은 기존 품질 게시기의 감사 행을 읽어 두 명세를 만들고 `prepare_input_check`로 두 워커의 실제 입력과 사용자 명단 해시를 검사한다. 이 단계에서 학습하거나 마감을 점유하지 않는다.
3. 자동 요청 생성기는 통과한 마감만 제출한다. 공용 품질 단계와 각 워커는 명세 및 검사 기록을 다시 대조한다. 같은 DAG에 두 모델 그룹이 있으면 두 `prepare` 성공 후에만 추천 관계표 적재와 구매 학습을 시작한다. 이 의존성은 공통 DAG의 고정 입력에도 적용한다. 학습 마감의 기존 중복 방지와 게시·복구 절차는 유지한다.

`sources`는 기존 모델별 입력 중 해당 마감에 준비한 값이다. 구매 `conversion_model`에는 `worker_inputs`와 스냅샷 파일 해시, 학습 설정, 비교 모델과 해시, 게시 정보를 넣는다. 추천 `rec_model`에는 표본 명세, 선택 근거, 행동·요청 및 관계표 등 기존 입력 참조와 검증 시작 시각, 게시 정보를 넣는다. 경로는 공유 ML 폴더에 있어야 한다. 상대 경로로 읽는 추천 파일은 생성될 명세의 폴더를 기준으로 한다. `request`·`quality_audit`·`binding`·`evaluation_period_utc`는 전달된 공통 요청, 모델별 설정과 감사 기록으로만 채운다. ML은 원본·표본·정답·평가 기간을 새로 정하지 않는다.

구매 재생에서 마감 이후의 평가 자료가 별도 스냅샷이면 `sources.conversion_model.evaluation_snapshot`을 지정한다. 생략하면 기존 단일 스냅샷 검사를 유지한다. 분리할 때는 다음 기준을 적용한다.

- `worker_inputs`와 `export_sha256`은 학습·검증용이다. 자료의 종료 경계는 `cutoff_utc`와 같아야 한다. 마감 정각부터의 관측·세션 결과·확정 정답이나 예측보다 늦은 행동이 있으면 중단한다. 미확정 세션에는 이후 결과를 채우지 않는다.
- `evaluation_snapshot`에는 월말 폴더 절대 경로 `snapshot`, 별도의 `snapshot_id`, 네 파일의 `export_sha256`, 각각 `path`와 `sha256`을 담은 `quality_audit`·`team_labels`·`confirmations`를 넣는다. 월말 감사의 실행 ID는 원본 재생 ID다. 두 스냅샷은 재생 ID·공식 2% 명단·표 버전·입력 및 정답 버전이 같아야 한다. 정답과 확정 시각은 각 스냅샷 ID로 따로 검증한다.
- 평가 구간은 요청에 고정된 `evaluation_period_utc`를 사용한다. 시작은 마감 이상, 종료는 월말 자료의 종료 경계 이하다. 평가 행과 비교에 필요한 행동 순서는 월말 자료에서만 읽는다. 구간 간 세션 중복, 마감 자료와 평가의 예측 ID 중복, 파일 해시 불일치가 있으면 중단한다. 월말 검증 근거는 `training_input.evaluation_snapshot`에 별도로 기록한다.

고정 명세 두 경로가 모두 설정된 경우에는 기존 두 경로와 출력 폴더가 공유하는 디렉터리 안에서만 입력을 읽는다. `ML_CONVERSION_RUN_SPEC` 또는 `ML_RECOMMENDATION_INPUT_MANIFEST`가 비어 있거나 없으면 마감별 명세와 참조 자료는 `ML_RETRAINING_OUTPUT_ROOT` 아래에 있어야 한다. 실행 요청에 적힌 경로로 허용 범위를 넓히지 않는다. 기존 고정 요청의 설정 요건은 그대로 유지한다.

마감별 구매 입력 검사는 비교용 파일 해시를 대조한 뒤 현재 구매 모델의 입력 6개와 선택한 보정 파일의 모델 연결, 장바구니 유무별 확률 두 개를 검증한다. 평가 행이 있으면 비교용 LightGBM을 읽고 변환기의 열 순서를 모델과 맞춰 본 뒤 첫 행의 입력 변환까지 확인한다. 학습과 예측은 수행하지 않는다.

마감별 추천 입력 검사는 관계표 생성에 쓸 행동 가중치 3개와 이력 구간을 확인한다. `cf_block_items`, `cf_max_items`, `cf_min_users`, `neighbors_per_item`은 모두 양의 정수여야 한다. 누락하거나 불리언·문자열·실수로 지정하면 거부한다. 혼합 순위 방식은 현재 순위 모델을 직접 읽고 입력 18개의 순서까지 대조한다. 현재 묶음(`current_bundle`)의 버전과 순위 방식, 현재 관계표와 혼합 순위 모델 파일의 해시를 확인한다. 평가 요청이 있으면 기존 관계표로 보이는 행동과 요청을 대조한다. 현재 모델과 두 관계표는 요청 전에 사용 가능해야 한다. 새 관계표의 재생 기준 준비 시각(`candidate_relation_ready_at_utc`)은 학습 마감보다 이를 수 없다. 요청과 정답 확정은 모두 평가 구간 안에 있어야 하며 종료 정각은 제외한다. 한 건이라도 맞지 않으면 공통 입력 검사 통과 기록과 실행 요청을 발급하지 않는다. 새 관계표 실물과 후보 점수 비교는 적재·학습 후에만 가능하다.

마감별 입력에서는 학습 전에 `T-RET-02`를 적용한다. 구매는 평가 구간에서 두 비교 모델 모두에 유효한 확정 행을 세션별로 한 번씩 세어 구매와 미구매가 각각 `conversion_sessions_per_label` 이상이어야 한다. 추천은 평가 요청 중 구매 정답이 있는 요청이 `rec_purchase_requests` 이상이어야 한다. 학습·검증용 요청은 세지 않는다. 기준을 충족하면 `check.json`의 `checks.<모델>.evaluation_counts`에 건수를 기록한다. 공용 품질 단계와 두 워커는 이 건수를 다시 검사하고 워커는 실제 선택 결과와 대조한다. 기존에 건수 없이 발급된 마감별 검사 기록은 새 실행에서 다시 생성한다.

한쪽이라도 기준 미달이면 해당 건수와 기준을 오류에 남기고 양쪽 학습·등록·게시 전에 중단한다. 검사 기록이 없으면 자동 요청을 보내지 않는다. 입력 형식이나 평가 기간이 먼저 맞지 않으면 해당 사유에서 중단한다. 학습 후 비교 단계의 기존 판정 기준은 유지한다.

두 마감별 명세를 갖춘 공통 요청을 준비할 때와 `input_check` 키 없이 직접 요청할 때는 구매 스냅샷의 처리 완료 경계를 먼저 확인한다. 구매 평가 자료가 별도로 없고 `complete_before_utc`가 구매 평가 종료 시각보다 이르면, 감사 정보·원천 버전·표본 명단과 관련 파일 해시를 대조한 뒤 `Insufficient replay coverage`에 두 시각과 평가 시작 시각을 남긴다. 추천 요청 파일은 해시만 확인하고 행을 해석하지 않는다. 이 거절로 통과 기록을 발행하지 않으며 두 모델 모두 학습할 수 없다. 직접 요청은 공용 감사 저장소를 읽기 전 단계에서 거절될 수 있다.

처리 완료 경계가 평가 종료 시각과 같으면 이 사유로 거절하지 않는다. 별도 구매 평가 자료(`evaluation_snapshot`)가 있으면 기존 구매 워커가 그 자료의 기간과 감사를 확인한다. 어느 경우든 직접 요청에 정상적인 양쪽 검사 기록이 없으면 실행을 허용하지 않는다. 1시간 재생 시험의 최종 증빙은 공용 Airflow에서 자료 범위 부족 사유와 양쪽 학습 미시작을 확인한 기록이다.

명세를 쓰기 전과 다시 읽을 때 두 모델의 배포 버전이 실제 달력 날짜를 포함하고 현재 버전과 다른지, 피처 버전이 공백이 아닌 문자열인지 확인한다. 어느 한쪽이라도 틀리면 두 모델 모두 학습을 시작하지 않는다. 워커도 게시 정보를 저장하기 전에 같은 조건을 검사한다.

두 명세는 `ML_RETRAINING_OUTPUT_ROOT/<run_id>/inputs/`에 `conversion_model.json`과 `rec_model.json`으로 남긴다. 두 입력이 통과해야 `check.json`을 고정하고, 마지막으로 `request.json`을 저장해 내용 전체를 반환한다. 중간 파일만으로 요청을 발행하지 않는다. 같은 실행을 재시도할 때는 내용이 같아야 한다. 공용 품질 단계는 두 명세와 통과 기록, 실제 감사 행의 해시를 대조하고 판정 설정 해시의 형식을 확인한다. 입력 준비와 모델별 워커는 실제로 읽은 판정 설정의 해시까지 대조한다. 같은 시도에서 원본이 바뀌면 기존 파일을 덮어쓰지 않고 중단한다.

마감별 검사 기록의 `checks.<모델>.code_version`은 입력 검사에 사용된 모델별 Git 커밋이다. 요청 값이 `null`이면 해당 실행 이미지가 제공하는 `ML_TRAINING_GIT_COMMIT`으로 확정한다. 공용 검사와 각 워커가 이 값과 요청의 실제 커밋을 대조한다. 기록에 커밋이 없거나 다르면 실행을 중단한다. 기존 고정 입력은 이 마감별 검사 형식을 사용하지 않는다.

학습 전에는 양쪽 명세를 모두 검사한다. 서비스 검증·온라인 피처 버전 조회·게시 후 추천 확인에는 해당 모델 명세와 실행 증빙을 사용한다. 다른 모델 파일이 사라져도 기존 복구 경로를 실행할 수 있다. 해당 모델의 명세 해시와 실행 정보는 계속 검증한다.

로컬 시험은 가상 두 마감의 명세 생성과 두 워커의 입력 선택, 오류 시 중단을 확인한다. 실제 감사·정답 발행, 공용 요청 생성기와의 연결, 같은 이미지에서 연속 두 마감의 실제 학습은 배포 환경에서 별도로 확인한다.

### 재생 재시작과 학습 마감 기록

재생 전체의 식별자인 `replay_run_id`와 개별 학습의 `run_id`를 구분한다. 재생 회차를 구분하려면 요청과 ML 입력 명세의 `selection`에 같은 `replay_run_id`를 제공해야 한다. 둘 중 한쪽만 제공하거나 빈 값·불일치·영문/숫자/밑줄/하이픈 이외의 문자가 있으면 입력 검사에서 실패한다. 식별자는 실제 제공된 재생 자료에서 확인하며 ML이 임의로 만들어 입력에 붙이지 않는다. 기존 구매 단독 시험은 공식 정답이 없는 `replay_run_id` 입력을 계속 거부한다.

두 입력에 식별자가 없으면 기존 마감 기록 형식과 중복 방지 동작을 유지한다. 둘에 같은 식별자가 있으면 기존 마감 키에 `replay-scoped-v1` 형식 표시를 조건부 저장하고, `training-cutoffs/replays/<replay_run_id>/<UTC 마감>.json`에 요청·선정 근거를 기록한다. 같은 재생·같은 마감의 새 학습은 차단하고, 동일 실행·입력의 재시도는 재사용한다. 다른 재생의 첫 학습은 기존 회차의 기록을 보존하면서 별도 기록을 만든다. 모델 게시 위치와 `current.json` 경로는 바꾸지 않는다.

이전 형식으로 이미 학습한 마감은 회차를 임의로 붙여 우회할 수 없다. 형식 표시와 기존 기록이 충돌하면 기본적으로 중단한다. 아래의 별도 연결 기록이 정확히 일치할 때만 기존 원문을 보존하면서 재생별 기록을 허용한다. 반대로 회차 형식으로 시작한 마감에 식별자를 빼도 중단한다. 기존 기록의 자동 삭제·이관은 하지 않는다. 새 코드·이전 코드를 동시에 실행하거나 입력 식별자만 바꾸어 재생을 시작한 것으로 간주하지 않는다.

위 사전 승인 방식이 적용되지 않는 기존 개별 검토 절차에서는 ML 담당이 실제 재생의 처음부터 시작한 기록, 첫 재학습 여부, 기존 마감 원문, 새 요청과 입력 선정 근거를 먼저 대조한다. 기존 비재생 학습에 재생 ID를 소급해서 붙이지 않는다. 검수 후 별도 승인된 게시 작업으로 다음 연결 기록을 저장한다. 워커는 이 기록을 읽기만 하며, 요청 본문으로 받거나 자동 생성하지 않는다.

- 위치: `<MODEL_PREFIX>/<model>/training-cutoffs/legacy-replay-approvals/<replay_run_id>/<정규화한 UTC 마감>.json`
- 필드: `format="legacy-replay-approval-v1"`, `legacy_key`, `legacy_sha256`, `model`, `replay_run_id`, `run_id`, `request_selection_sha256`만 사용한다.
- `legacy_key`는 기존 마감 원문의 정확한 객체 키, `legacy_sha256`은 그 원본 바이트의 SHA-256이다. 기존 원문은 요청·선정 근거를 담은 비재생 형식이어야 하고 모델·마감이 같아야 한다. 새 학습 `run_id`는 기존 실행과 달라야 한다.
- `request_selection_sha256`은 실제 `prepare`의 검증된 전체 요청·선정 근거를 `{"request": frozen, "selection": selected}`로 묶고 `ml.conversion_model.models.logistic.bundle_registry.encode`로 직렬화한 바이트의 SHA-256이다. `frozen`의 `cutoff_utc`와 비어 있지 않은 `previous_cutoff_utc`는 `utc(...).isoformat()`으로 정규화한다. `targets`, 코드 버전, 모델별 입력 연결을 포함한 나머지 필드를 제거하지 않는다. 연결 기록 자체도 같은 `encode` 형식으로 저장한다.
- 연결 기록 게시에는 기존 `ml.trial_registry.put_once`를 사용해 다른 내용으로 덮어쓰지 않는다. 게시 승인과 실제 재학습 승인은 별개다. 이 문서와 코드 반영만으로 실제 연결 기록이 게시됐다고 간주하지 않는다.

#### 기존 학습 마감과 새 재생 연결하기

기존 비재생 기록과 같은 마감에 새 재생을 시작할 때만 사용한다. 먼저 두 번째 재생이 처음부터 시작됐고 이번이 그 재생의 첫 학습인지 확인한다. 이전 실행의 재시도나 이미 재생별로 기록된 마감에는 새 연결을 만들지 않는다.

구매와 추천을 각각 검토한다. 기존 작업 환경의 `MODEL_BUCKET`과 `MODEL_PREFIX`를 사용한다. `--legacy-key`에는 버킷을 제외한 기존 마감 객체의 키를 넣는다. 키는 모델과 정규화한 UTC 마감으로 계산한 경로와 같아야 한다.

`--prepared`는 해당 모델의 `prepare`에서 마감 기록을 쓰기 직전의 두 값을 담은 JSON 파일이다. `request`에는 `gate`가 반환한 전체 실행 문맥을, `selection`에는 `validate_training_input`을 통과한 해당 워커의 선정 결과 전체를 넣는다. 최상위 키는 이 두 개만 허용한다. 공통 요청 원문이나 선정 결과의 해시만으로는 부족하다. 준비 단계가 멈춰 두 값이 없으면 같은 요청과 입력으로 마감 점유 전까지 검수해 확보한다. 다른 실행의 자료를 복사하거나 누락된 필드를 추정하지 않는다.

저장소 루트에서 실제 검수 자료를 지정해 미리 본다. 아래 셸 변수는 이번 명령에 넣을 값을 가리키며 공용 설정에 추가하지 않는다.

```sh
python -m ml.retraining.replay_approval --legacy-key "$LEGACY_KEY" \
  --replay-run-id "$REPLAY_ID" --run-id "$TRAINING_RUN_ID" --prepared "$PREPARED_JSON"
```

기본 동작은 읽기 전용이다. 출력의 `bucket`, `key`, `approval`을 원 기록 및 새 실행과 대조한다. `review_sha256`은 이 세 항목 전체의 검토값이다. 게시 승인을 받은 뒤에만 같은 명령 끝에 `--publish-reviewed-sha256 "$REVIEW_SHA256"`을 붙여 검토값을 전달한다. 검토값은 권한이나 승인 절차를 대신하지 않는다.

입력이나 게시 대상이 달라지면 다시 검토한다. `verified`는 새로 썼거나 같은 기록이 이미 있어 원문 대조를 통과했다는 뜻이다. 다른 내용이 이미 있으면 중단한다. 게시 중 기존 마감이 변경됐다면 자동으로 되돌리지 않고 두 객체를 대조한 뒤 진행한다. 재생별 마감 점유는 이후 워커의 `prepare`에서 수행한다. 이 명령은 학습·등록·서비스 교체를 시작하지 않는다.

재생별 형식 표시를 조건부로 저장할 때 충돌(HTTP 409·412)이 발생하고, 다시 읽은 기존 내용이 형식 표시와 다를 때만 연결 기록을 확인한다. 기존 내용이 형식 표시와 같으면 그대로 재사용한다. 읽기·쓰기 자체의 오류나 저장 성공 후의 원본 바이트 불일치는 연결 기록으로 대체하지 않고 학습 전에 중단한다.

워커는 기존 마감의 원본 해시와 연결 기록의 모든 필드를 대조한다. 연결 기록이 없거나 일치하지 않으면 학습 전에 중단한다. 일치하면 재생별 키에 조건부 저장하며 같은 실행·입력의 재시도만 재사용한다. 기존 비재생 실행의 동일 입력 재시도도 원래 마감 경로에서 계속 가능하다. 처리 중 기존 원문이 바뀌면 중단하며 자동 복구·덮어쓰기를 하지 않는다. 공용 DAG의 직렬 실행과 기존 객체를 수정하지 않는 운영 조건은 계속 필요하다. 두 모델은 각각 검수·연결 기록이 필요하며 모델 게시 경로·공용 DAG·환경변수를 바꾸지 않는다.

새 재생의 첫 요청은 그 재생에 직전 학습이 없는지 확인한 뒤 `previous_cutoff_utc=null`로 준비한다. 이후에는 같은 재생의 직전 마감만 넘긴다. ML은 이 값을 자동 초기화하지 않으며, 같은 마감·더 늦은 마감이 직전 값으로 남으면 기존 주기 검사에서 중단한다. 이 규칙의 실제 자료·공용 Airflow 적용은 로컬 회귀시험과 별도로 검증한다.

공통 DAG는 요청 최상위의 `replay_run_id`를 모델별 요청에 그대로 전달한다. ML 파일 입력 어댑터는 해시를 확인한 명세의 `selection.replay_run_id`를 읽어 요청과 대조한다. 이 연결은 기존 인프라 코드를 호출하며, 인프라 요청 생성기를 ML에서 추가하지 않는다.

통합 검증은 다음 순서로 진행한다. 같은 실행의 감사 객체·정제 행동·요청과 구매 정답·관심 목록의 실제 게시 시각을 먼저 확보한다. ML이 받은 자료로 입력 명세와 체크섬을 구성한 뒤, 기존 마감 기록과 충돌하지 않는지 조회하고 공통 Airflow에서 실행한다. 품질 실패 시 중단, 복원 후 재시도 시 재교체 없음, 새 재생 첫 학습의 진행 여부를 실행 ID·태스크 상태·로그로 남긴다. 자료나 실제 실행 결과가 없으면 해당 항목은 미확인으로 둔다.

| 단계 | 처리 작업이 제공하는 값 또는 동작 |
|---|---|
| 입력 고정 | `training_input(context)`가 돌려준 `snapshot_id`와 표별 `delta_versions`가 요청과 일치해야 한다. 표 버전은 0 이상의 정수이며 `true`나 `1.0`은 거부한다. 표본 버전도 요청과 일치해야 하고 비율은 공용 2%다. 최신 학습 행동 시각과 구매의 최신 정답 확정 시각은 모두 마감 미만이어야 한다. |
| 모델 생성 | 추천은 `build_relations(context, selected)` 후 `train(context, selected, retriever)`로 LightGBM을 학습한다. 구매는 `retriever=None`으로 로지스틱 회귀를 학습한다. 결과는 변경 불가능한 후보 버전 ID다. |
| 비교 | `compare(context, candidate)` 결과는 실행 번호와 현재·후보 버전을 포함한다. 추천의 세 비교는 동일 요청·사용자·적격 정답의 순서로 만든 순위 파일에서 추천 평가기를 실행해 얻는다. 각 비교 묶음에 `steps.population_digest`가 계산한 `population_sha256`을 기록한다. 구매는 구매 평가기의 세션 가중 AP·브라이어와 사용자별 짝지은 신뢰구간, 후보 3일 평가 결과를 사용한다. |
| 평가 판정과 후보 등록 | 평가 결과가 `keep`(기존 모델 유지) 또는 `defer`(판정 보류)이면 새 후보를 등록하지 않고 현재 서비스 모델을 유지한다. 전달된 `release_candidate(context, candidate)`로 이 실행 소유의 후보 별칭을 정리한다. `candidate`이면 추천 워커가 교체 후 응답을 검사할 수 있는지 먼저 확인한다. 워커와 실제 입력 어댑터 중 어느 한쪽이라도 정상 추천 확인 함수를 제공하지 않으면 묶음 생성과 등록 전에 `defer`로 보류한다. 그 외에는 후보를 등록한 뒤 서비스 검증 결과를 확인한다. 구매에는 이 추천 검사를 요구하지 않는다. |
| 등록 후 서비스 검증 | 검증 결과가 `True`이면 교체를 시도한다. 그 외에는 `defer`로 끝내고 후보 별칭을 정리한다. 로컬 등록 결과(`registration-result.json`)의 JSON·문자 인코딩이 잘못됐거나 객체 형식이 아니면 즉시 보류한다. 등록 버전과 파일은 보존하고 현재 서비스 모델은 유지한다. 별칭 정리는 인프라의 PostgreSQL 잠금 안에서 실행 ID와 배포 버전이 모두 일치할 때만 수행한다. |
| 교체·복원 | `switch(context, candidate)`는 예상한 현재 버전을 조건부로 교체하고 직전 버전을 반환한다. `serving_version_is_healthy`가 실패하면 `rollback(context, candidate, previous)`로 복원한다. 인프라 게시기는 교체·복원 완료 시 소유 후보 별칭을 정리한다. `apply`는 오류 시 10초 간격으로 최대 2회 재시도하며 학습·등록 태스크를 다시 실행하지 않는다. 현재 버전 파일을 쓴 뒤 응답이 유실됐으면 기존 게시 기록으로 이어간다. 재조회 시 통신 오류 또는 JSON 디코딩 실패로 교체 여부가 불분명하면 후보를 해제하거나 보류로 끝내지 않는다. 기존 재시도에서 게시 상태와 API 응답을 다시 확인하며 이미 복원한 경우 재교체하지 않는다. |

공통 DAG에서는 후보 정리 콜백을 생략하지 않는다. 별칭 정리나 게시 중 예외를 성공으로 바꾸지 않으며, 재시도까지 실패하면 태스크 오류로 남긴다. PostgreSQL 연결은 기존 인프라의 `REC_POSTGRES_DSN` 설정을 사용한다. ML 코드에서 별도 잠금·게시기를 만들지 않는다. 인프라가 호출하는 `live_feature_version(context)`는 실시간 입력의 피처 정의 버전을 제공해야 한다.

## 적재·등록을 다시 시도할 때

관계표 적재에서는 PostgreSQL 연결 시간 초과 또는 연결 유실(서버 재시작·주 서버 전환 중의 `57P01` 포함)이 확인된 경우만 일반 실패로 전달해 공용 재시도 설정을 따른다. 여러 주소에 대한 접속 실패가 한 오류로 묶이면 모든 시도가 연결 시간 초과로 확인될 때만 재시도한다. 연결 정리 도중 오류가 나면 앞선 원인도 검사한다. 검증·SQL·인증(`28P01`)·권한 오류와 원인 불명은 `AirflowFailException`으로 중단한다. 같은 실행에서 같은 내보내기 자료만 사용하며, 이미 완료된 `ready` 버전은 행을 다시 쓰지 않고 대조한다. ML 작업 안에 별도 재시도 횟수나 대기 시간은 두지 않는다.

등록은 실행·모델·배포 버전별로 기존 묶음 아래 `registration/run.json`을 조건부 저장한다. 재시도 시 실험, 태그, 묶음·학습 기록의 해시와 이미 기록한 지표를 확인한다. 일치하는 중단 실행은 다시 사용하고, 생성 결과가 불분명하거나 다른 실행이면 새로 만들지 않고 중단한다. 이미 등록된 버전도 요청한 실험 번호와 실행의 실험 번호가 같아야 한다. 등록 예약 원본과 공통 태그·실행 식별자·묶음 및 학습 기록의 해시를 대조하고 실행의 활성 상태, 지표, 기존 파일과 예측을 확인한다. 예약 기록과 두 해시 태그가 모두 없는 구형 완료 실행은 기존 태그와 파일·예측을 대조하며 이력을 수정하지 않는다. 등록 실패 후 상태를 기록하다가 권한 오류가 발생해도 재시도를 중단한다. 저장소 연결·시간 초과 등 식별된 일시 오류만 재시도 대상으로 전달한다. 관계표 적재 도중 연결 오류에 서로 다른 원인과 처리 중 예외가 함께 남으면 재시도하지 않는다. 권한 오류를 해결하려고 ML에서 인증을 바꾸거나 예약 기록을 삭제하지 않는다.

등록 중 PostgreSQL 단일 접속의 `ConnectionTimeout`과 MLflow가 직접 감싼 HTTP 연결·읽기 시간 초과(`ConnectTimeout`·`ReadTimeout`)도 공용 스케줄러에 재시도 대상으로 전달한다. 여러 DB 주소의 실패가 섞였거나 HTTP 오류 응답이 있거나 원인에 입력·품질·인증·권한 오류가 있으면 중단한다. 예외 문구만으로 재시도를 허용하지 않는다. 실제 재시도 여부와 횟수·간격은 공용 DAG 설정을 따른다.

추천은 교체 전 [실제 검수 요청](docs/SERVICE_VALIDATION.md)을 먼저 확인한다. 교체 후 기존 게시자의 버전 확인에 이어 같은 HTTP 연결로 모델 정보, 추천 응답, 모델 정보를 차례대로 조회한다. 요청 ID와 상품 순서, 정상 응답 여부, 모델·관계표·순위 방식과 선택 파일 해시를 대조한다. 대체 응답이나 불일치는 기존 복구 경로를 따르며, 예외는 복구 후 다시 전달한다. 구매 교체 절차는 유지한다. 같은 연결만으로 프록시 뒤의 파드별 응답까지 입증할 수는 없다. 배포 환경의 실제 요청과 두 번 연속 자동 실행은 별도 검수 대상이다.

## 추천 학습과 비교

### ML 처리 작업 생성과 담당 경계

공통 DAG의 `MLO_TRAINING_WORKER`에는 `ml.retraining.recommendation_worker:create_worker`를 지정한다. 생성 함수는 설정만 읽고, 실제 태스크에서 처음 사용할 때 ML 입력 어댑터를 만든다. DAG를 읽는 시점에는 DB 연결·학습·등록을 하지 않는다.

| 환경변수 | 용도 |
|---|---|
| `ML_RECOMMENDATION_INPUT_FACTORY` | 파일 입력만 검사할 때는 `ml.retraining.recommendation_inputs:create_inputs`를 쓴다. 이 경로에서는 교체를 보류한다. 실제 서비스 검수는 `ml.retraining.service_validation:create_recommendation_inputs`와 같은 실행의 요청을 사용한다. 가상 시험용 어댑터를 실제 입력으로 지정하지 않는다. |
| `ML_RECOMMENDATION_INPUT_MANIFEST`, `ML_RECOMMENDATION_INPUT_SHA256` | 실행할 입력 명세 JSON의 경로와 SHA-256. 실제 입력과 실행 요청의 스냅샷·표 버전·표본·마감·현재 모델을 대조한다. |
| `ML_RETRAINING_OUTPUT_ROOT` | 태스크가 함께 읽는 실행 결과의 절대 경로. 아래에 `run_id/rec_model/`을 만든다. |
| `REC_POSTGRES_DSN` | 기존 상품 관계 테이블 적재·검수 함수와 인프라의 ready 확인 함수가 사용하는 배포 환경의 접속 설정. |
| `MODEL_BUCKET`, `MODEL_PREFIX` | 기존 인프라와 같은 모델 버킷·접두 경로. ML의 모델별 학습 마감 기록도 이 위치를 사용한다. |
| `MLFLOW_TRACKING_URI`, `MLFLOW_EXPERIMENT_ID` | 기존 ML 등록 함수가 사용할 등록 서버·실험 번호. 인증 설정은 실행 환경에서 제공한다. |
| `ML_CONVERSION_WORKER_FACTORY` | 구매 연결은 `ml.retraining.conversion_worker:create_worker`를 지정한다. 미설정이면 구매 태스크는 오류로 중단한다. 실제 입력·DAG 연결은 미확인이다. |

입력 어댑터는 **ML 담당 코드**다. 데이터 담당이 제공한 스냅샷·세션 이력·정답을 읽고 아래 ML 호출 형식으로 연결한다. 데이터 생성·정답 판정·DB 스키마·Airflow 배포를 이 어댑터에서 재구현하지 않는다. 아래 기존 요청 공급 함수 외에 다음 메서드가 필요하다.

| 메서드 | 제공 내용 |
|---|---|
| `training_input(context)` | 기존 입력 검증 필드, `sample_user_list_sha256`, 상품 관계 테이블 생성에 쓰는 자료 명세 해시 `relation_data_version`. |
| `publication(context)` | 미리 정한 새 `deploy_version`, 입력 정의 `feature_version`, 학습·호출에 공통으로 쓸 `policy`. 배포 번호를 학습 결과 해시로 대체하지 않는다. |
| `build_relations(context, selected, output)` | 고정된 입력과 마감으로 기존 상품 관계 테이블 생성기를 호출하고 원본 CSV·JSON·명세·생성 기록이 있는 폴더를 반환한다. 재시도에는 같은 원본을 사용한다. |
| `live_feature_version(context)` | 현재 실시간 입력의 실제 정의 버전. 후보의 버전으로 대신 채우지 않는다. |
| `serving_validation_passed(context, candidate, registration)` | 해당 후보에 대한 서비스 사전검증 결과. 명시적인 `True`일 때만 통과하며, 미확인을 통과로 바꾸지 않는다. |

추천 비교 평가는 상위 10개를 기준으로 한다. 게시할 `policy.json`의 `recommendation_limit`이 정수 10일 때만 진행한다. 값이 빠졌거나 다르면 입력 준비에서 중단한다. 중간 단계부터 다시 실행할 때도 저장된 정책을 관계표 생성과 학습·비교 전에 확인한다.

처리 작업은 원본 상품 관계 테이블의 입력·마감·체크섬을 확인한 뒤 `ml.rec_model.load_postgres_relations.load_relations`를 호출한다. 이 함수의 ready 검수 결과가 맞아야 학습한다. 요청의 후보·입력 18개는 아래 기존 학습·호출 재구성 검사도 통과해야 한다. 요청별 정책이 게시할 `policy.json`과 다르면 학습을 중단한다.

출력은 기존 `candidate/`, `evaluation/`에 실행 요청·선정 근거·상품 관계 테이블 검수·배포 버전 연결 기록을 더한 구조다. 학습 결과의 내용 해시와 `rec-날짜-순번` 배포 버전을 따로 보존한다. 세 비교를 통과한 후보만 기존 `ml.trial_registry.register_trial` 형식으로 묶어 등록한다. 자료가 부족하거나 판정이 보류되면 등록하지 않는다.

등록 대상에는 순위 모델과 CF 상품 관계 테이블이 함께 들어간다. `registration-inputs.json`은 같은 스냅샷·표본·마감의 근거를 대조한 뒤 순위 학습, 조기종료, CF 생성에 실제로 쓰인 마지막 행동 시각을 각각 기록한다. 등록 태그에는 이 세 시각 중 마지막 값을 쓰고 독립 평가의 행동은 포함하지 않는다. 순위 학습만의 시각을 담은 원본 `candidate/training.json`은 바꾸지 않는다. 기존 DB·MLflow 시각 일치 검사는 유지하므로 검증된 상품 관계 테이블 시각과 등록 시각이 다르면 중단한다.

실행 요청·선정·검수 기록은 같은 파일시스템의 임시 파일을 완성하고 동기화한 뒤 원자적으로 공개한다. 중단으로 부분 JSON을 공개하거나, 동시 실행이 다른 값을 덮어쓰지 않는다. 이미 존재하는 기록이 손상됐거나 값이 다르면 중단하며 자동으로 고쳐 쓰지 않는다.

등록은 시험용 묶음과 `candidate`까지만 수행한다. 현재 버전 교체·복구·공유 잠금은 기존 인프라 `PublishingWorker`가 담당한다. 입력 어댑터의 실제 자료 연결, 공통 실행 환경의 설정, 실제 서비스 사전검증까지 확인하기 전에는 전체 연동 완료로 보고하지 않는다.

추천 재학습은 기존 추천 버전과 비교 묶음을 요구한다. 최초 추천 모델은 공식 학습·평가 뒤 등록하고 현재 버전 파일로 API 로딩을 확인한다. 이후 추천 재학습 시험을 실행한다.

추천 서비스 사전검증은 기존 게시기의 `current()`로 실제 현재 버전 파일을 읽는다. 배포 번호가 요청의 `current_version`과 같고, 현재 묶음·후보·실시간 입력의 피처 정의 버전이 같아야 검수를 진행한다. 현재 버전이나 정의 버전이 없거나 다르면 교체를 보류한다. 구매 처리 작업도 같은 현재 버전·피처 정의를 검사하며, 운영 환경에서의 검증은 별도로 수행한다.

### 고정 파일을 읽는 ML 입력 어댑터

`recommendation_inputs.py`는 이미 제공된 자료를 ML 함수의 입력으로 변환한다. 데이터 생성·세션 발급·정답 판정·요청 선정 규칙을 만들지 않는다. 기존 공용 명단을 그대로 읽으며 사용자를 다시 추출하지 않는다. 입력 표에 `raw_session_id`만 있고 `session_id`가 없으면 중단한다.

실행 명세는 **ML 내부 설정**이다. 데이터 담당에게 새 표를 만들라고 요구하는 계약이 아니다. 제공된 표와 읽기·정답 기록을 대조해 아래 값을 준비해야 한다. 누락된 시각이나 세션을 가정해 실행하지 않는다.

| 명세 항목 | 읽는 내용 |
|---|---|
| `binding`, `selection` | 기존 `training_input`의 스냅샷·실제 Delta 테이블 버전·표본·마감·현재 모델 및 마지막 학습 행동 시각. `selection`에는 공용 사용자 명단 내용의 SHA-256도 기록한다. |
| `sample_manifest` | 기존 공용 2% 명세(`version`, `tiers` 형식)의 `path`, `sha256`. 연결된 사용자 목록도 기존 `team_users`로 검수한다. |
| `events`, `requests` | 각각 Parquet 또는 JSONL 파일의 `path`, `sha256`. 상대 경로는 이 명세의 위치를 기준으로 한다. 파일 이름·수정 시각 대신 실제 내용 해시를 확인한다. |
| `publication` | 새 배포 버전, 입력 정의 버전, 공통 학습·호출 정책. |
| `relations` | 당시 사용한 상품 관계 테이블 버전별 `neighbors` 파일과 SHA-256, `data_cutoff_utc`, `ready_at_utc`가 필요하다. 준비 시각은 재생 기준 UTC 초 단위로 기록한다. 시각이 누락되거나 읽기 시각과 같거나 늦으면 요청을 거절한다. |
| `interest_batches` | 각 항목의 `cutoff_utc`는 중복 없는 UTC 자정, `available_at_utc`는 실제 게시 시각(UTC, 소수점 아래 최대 6자리)이다. 게시 시각이 읽기 시각보다 이른 배치만 사용한다. 배치가 없었다고 확인한 경우에만 빈 배열 `[]`을 쓴다. 필드 누락, 빈 객체, 문자열과 `null`은 거절한다. |
| `validation_start_utc`, `evaluation_period_utc` | 학습·조기종료 경계와 독립 평가 구간. 마감·12월 제외·시연별 구간 길이를 검사한다. |
| `candidate_relation_ready_at_utc` | 고정 평가에서 비교할 새 상품 관계 테이블의 재생 시각상 사용 가능 시각. 실제 PostgreSQL ready 확인 시각과 별개이며 임의로 마감 시각을 복사하지 않는다. |
| `current_bundle` | 현재 `version`, `mode`, `retriever_version`, `ready_at_utc`. `hybrid`이면 `ranker`의 경로·SHA-256도 필요하다. |
| `serving_check_path` | 등록 후 서비스 검수 결과 파일의 위치. 미지정·파일 없음이면 통과하지 않는다. `run_id`, `rec_model_version`, `retriever_version`, `live_feature_version`, `status`, `checked_at_utc`를 대조한다. 실제 서비스 검수 수행 자체를 대신하지 않는다. |

초기 이력과 재생 중 생성한 일별 관심 배치를 함께 쓰면 원본에서 초기 배치로 확인한 가장 이른 마감 한 개에만 `seed_input: true`를 표시한다. 이후 일별 배치가 공개되면 해당 배치의 관심 집계에는 초기 마감부터의 재생 행동만 넣는다. 이전 구매 제외, 상품 정보와 현재 세션 이력은 그대로 유지한다. 표시가 없는 기존 명세에는 별도 시작 경계를 가정하지 않는다. 게시 시각이 확인되지 않은 날은 자정으로 대신하지 않는다.

이벤트 파일은 `event_id`, `event_time_utc`, `source_file`, `source_row`, `session_id`, `raw_session_id`, `user_id`, `product_id`, `event_type`, `price`를 읽는다. 브랜드·카테고리는 있는 값을 사용한다. 현재 REES46 학습기의 내부 키는 숫자형이므로 ID 문자열을 손실 없이 변환할 수 있어야 한다. 시각을 초 단위로 잘라 바꾸지 않으며, 하위 초 정밀도 입력이면 명시적으로 중단한다. 행은 제공된 시간·동시각 행동 순서를 유지한다.

Spark Parquet는 UTC 열도 시간대 표시 없는 timestamp로 내보낼 수 있다. ML 읽기 경계에서는 이름이 `_utc`로 끝나는 Parquet timestamp 열만 UTC로 해석해 명시적인 UTC 문자열로 전달한다. 원본 Parquet·행 순서·시각 값·체크섬은 바꾸지 않는다. 다른 시간대의 UTC 열과 나노초를 조용히 잘라야 하는 입력은 거부한다. `_utc`가 아닌 열이나 시간대 없는 JSONL 문자열에는 이 해석을 적용하지 않으며 기존 시각 검사를 유지한다.

요청 파일은 `request_id`, 연결할 `event_id`, `session_id`, `user_id`, `split`(`training`·`validation`·`evaluation`), `visible_event_count`, `read_at_utc`, `truth_final_at_utc`, `eligible_purchase_ids`, `last_raw_session_event_utc`, `browser_purchase_ids`, `retriever_version`을 사용한다. `visible_event_count`는 해당 요청에서 실제로 읽을 수 있던 이벤트 파일의 앞부분 길이로, 같은 시각의 뒤 행동까지 섞지 않기 위한 값이다. 정답·브라우저 구매 목록은 명시적인 배열로 받아야 한다. 요청 ID와 행동 ID를 같은 값으로 덮어쓰지 않는다.

어댑터는 행동 이력과 상품 관계 테이블을 한 번만 보관하고 요청별로 정확한 이력 범위를 참조한다. `request_replay.py`가 이력 범위 순서로 상태를 갱신하며 기존 `reconstruct_prior_interest`, `request_team_candidates`, 가격 정책과 순위 보조 입력 계산을 사용한다. 학습에 전달하는 요청 순서는 원래 파일 순서로 복원한다. 검수 경로는 별도 재생 상태로 후보·순서·출처·입력 18개를 대조한다. 기존 전체 이력 재구성과의 경계 시험 및 저장 모델 해시 일치 시험을 유지한다. 파일 내용은 캐시 사용 전과 단계 종료에도 SHA-256으로 재확인한다.

평가에서는 요청을 파일 순서대로 읽으며 요청 ID의 중복과 필수 필드를 모든 구간에서 검사한다. 현재 모델과 후보 모델의 관계표를 비교할 때는 같은 요청의 읽기 시각과 이력 범위, 관심 배치가 같을 때만 이전 세션 관심을 한 번 계산한다. 상품 후보와 입력 피처는 관계표마다 따로 계산하고, 검수 경로에서도 각각 독립적으로 재구성한다. 마지막 평가 요청 뒤의 행이나 파일 해시에서 오류가 발견되면 비교 결과를 확정하지 않는다. 요청 ID 집합과 행동 이력은 계속 메모리에 남는다.

입력 근거는 `ml-event-prefix-v2` 형식으로 이력 범위 해시·요청 행동·정책·상품 관계 테이블·배치·읽기 시각을 묶는다. 이전 `inline-json-v1`과 해시 형식이 다르므로 기존 학습 증빙을 같은 값으로 간주하지 않는다. 후보·입력·모델 값이 같더라도 증빙 형식이 달라지면 새 실행 폴더를 사용한다.

상품 관계 테이블은 기존 `reco.cf.fit`을 호출해 상품 관계표 적재 형식으로 내보내며 `serving.sqlite`를 만들지 않는다. 새 ML 내보내기의 `cf-ml-` 버전은 입력 명세·정책·마감·실제 CF 사용 기록·관계 내용의 해시를 포함한다. 관계 내용이 같아도 실제 입력이나 마지막 행동이 다르면 버전을 구분한다. `ml/rec_model/relation_provenance.py`가 이 형식을 확인하며 기존 내보내기 형식도 계속 읽는다. 입력·정책·마감이 같은 재시도에서는 기존 결과를 검수해 재사용한다. 내보내기 직후 중단된 경우에도 같은 파일인지 확인한 뒤 이어간다.

`tests/test_recommendation_inputs.py`는 실행 명세와 파일을 만드는 가상 예제를 포함한다. 공식 인계 ZIP의 후보별 특징 표만으로 세션 이력·정답 확정 시각·실제 읽기 시점까지 검증됐다고 간주하지 않는다. 이 근거를 갖춘 실제 입력으로 전체 연결을 확인하기 전에는 실제 입력 연결이 완료된 것으로 보고하지 않는다.

ML 처리 작업에서 `RecommendationStages(run_directory, provider, layout="dev")`의 `train`과 `compare`를 위 두 콜백으로 사용한다. 두 태스크가 같은 실행 전용 저장 위치를 읽어야 한다. 현재 처리 작업과 고정 파일 어댑터는 `layout="dev"`를 사용하며, `ml.rec_model.ranking_training.fit_ranker`와 `ml.rec_model.evaluation.comparison`을 호출한다. 순위 학습 코드가 사용하는 기존 `reco` 모듈은 ML 처리 작업의 Python 경로에 `data-pipeline/`을 추가해 읽는다.

| 제공 함수 | ML 단계에서 필요한 값 |
|---|---|
| `sample_users(context)` | 고정한 공용 2% 사용자 ID 문자열 집합. 입력 준비 단계가 준 `sample_user_list_sha256`과 실제 명단을 대조한다. |
| `fit_queries(context, selected)` | 순위 학습 형식의 학습·조기종료 요청 묶음과 둘을 나누는 UTC 시각. 아래 `team_input`과 `session_id`, 후보별 `sources`도 필수다. 각 요청은 당시 사용 가능했던 상품 관계 테이블 버전과 준비 시각, 실제 가격 0 결측 정책의 순서 있는 float32 입력 18개, 구매 정답과 이용 가능 시각을 담는다. 학습과 조기종료는 각각 자기 구간 종료 전에 확보한 정답만 쓴다. |
| `current_bundle(context)` | 현재 버전, 준비 시각, 상품 관계 테이블 버전, 규칙 또는 혼합 순위. 혼합 순위에는 현재 모델 파일과 SHA-256도 필요하다. |
| `evaluation_period(context)`, `evaluation_queries(context, old_relation, new_relation)` | 월말 세 정기 마감에는 위 18시간 구간을 적용한다. 그 외 일반 시연은 한 주기(T-RET-07, 현재 6시간)를 사용하며 구간의 시작은 학습 마감 이후 또는 정각이다. 이전·새 상품 관계 테이블의 요청 번호·사용자·구매 정답·시각을 대조하고 종료 전 정답이 확정된 요청을 평가한다. |

공급자는 각 학습·조기종료·평가 요청에 `team_input`을 제공한다. `rows`는 요청 당시 보이는 `(Event, session_id)` 목록 또는 공유 이력 범위이며 과거 관심·구매 이력을 포함한다. `config`는 고정 정책, `neighbors`는 해당 버전의 상품 관계 테이블 내용, `browser_purchases`는 당시 브라우저 구매 목록, `interest_batches`는 명시한 `InterestBatch(cutoff, available_at)` 목록이다. 홈 읽기라면 `feature_read_at`도 전달한다. 게시 시각을 임의로 UTC 자정으로 채우지 않는다. 고정 파일 어댑터는 `event_id`로 기준 행동을 찾고 요청 ID와 구분한다. 기존 직접 공급자에서 행동 ID를 요청 ID로 사용한 형식만 생략 시 호환한다. `as_of`는 행동 시각 또는 홈의 피처 읽기 시각이다.

ML 단계는 공유 이력에 별도 재생 상태를 적용하거나 기존 목록 입력에 `prepare_team_training_request`를 적용해 입력을 다시 만든다. 양쪽 모두 호출용 `request_team_candidates`를 사용한다. 공급받은 후보 ID·순서·출처·입력 18개·순위 보조값이 재구성과 다르면 학습·평가를 중단한다. 원본 이력·배치 게시 시각·정책의 해시, 해시 형식, `input_route=team`, 실행 Git 커밋을 후보 기록에 연결한다. 원본 배열만 전달하는 이전 공급자는 거부한다. 이 검사는 공급 자료와 실제 읽기 응답의 일치를 증명하지 않으며, 그 대조는 서비스와 공용 DAG 연동 시 필요하다.

학습·조기종료 구간에서 양성·음성 후보가 모두 있는 요청마다 공급자가 고정된 원본에서 구한 `last_raw_session_event_utc`를 전달한다. 이 시각은 요청 시각부터 구매 정답을 사용할 수 있게 된 시각 사이에 있어야 한다. `candidate/training.json`의 `input_timing`은 두 구간 각각의 마지막 요청 시각, 마지막 원본 행동 시각과 해당 요청 ID를 기록한다. `train_cutoff_time_utc`는 학습 구간에 쓰인 마지막 원본 행동 시각이다. 공급자가 요약한 `last_training_event_utc`와 다르거나 요청별 근거가 빠지면 후보를 만들지 않는다.

평가 요청은 구간 시작 정각부터 포함한다. 구간이 학습 마감 정각에 시작해도 같은 규칙을 쓴다. 요청과 정답 확정은 모두 평가 종료 전에 있어야 하고, 비교에 쓰는 기존 모델과 각 상품 관계 테이블은 요청 전에 준비돼 있어야 한다.

평가 요청이 네 순위 파일 모두에서 0건이면 사용자 수 0·지표 및 신뢰구간 미산출을 기록하고 `defer`로 끝낸다. 현재 모델은 유지하며 등록·교체를 호출하지 않는다. 요청·사용자·정답이 서로 다르거나 한쪽 결과만 누락되면 오류다.

세 비교는 이전·새 상품 관계 테이블에 같은 규칙을 적용한 결과, 새 상품 관계 테이블에서 규칙순과 LightGBM 결합 순위를 비교한 결과, 현재 서빙 조합과 새 조합을 비교한 결과다. 후보·순위 목록 네 벌과 사용자 단위 신뢰구간을 남긴다. 상품 관계 테이블 비교의 후보 파일은 결합 방식 비교의 기준 파일과, 결합 방식 비교의 후보 파일은 서빙 묶음 비교의 후보 파일과 SHA-256이 같아야 한다. 다른 결과를 섞은 보고서는 자료가 부족해도 등록 판정 전에 거부한다. 동일 입력으로 태스크를 재시도하면 요청 내용과 모델·평가 파일의 SHA-256을 확인한 뒤 기존 결과를 돌려준다. 재시도 중 입력이나 파일이 달라지면 중단한다.

실행 후 `candidate/ranker.txt`, 실제 마지막 학습 행동 시각·학습 Git 커밋·입력 및 모델 해시를 담은 `candidate/training.json`, `evaluation/report.json`이 생성된다. 모델 등록·서비스 배포는 이 단독 시험 이후에 검증한다. Delta·세션별 읽기와 실제 상품 관계 테이블 공급은 공용 데이터 처리 경로에서 연결한다.

### 추천 학습 전 입력 검사

학습·검증 요청을 행동 이력 순서로 재구성하고, 각 요청의 후보와 입력 행렬을 검사한 뒤 다음 요청으로 넘어간다. 원본 요청과 행동 이력, 중복 검사에 쓰는 키는 계속 보관한다. 마지막 행동 시각이 같으면 원본에서 앞선 요청의 판정을 유지한다. 검사 종료 시 원본 파일의 해시를 다시 대조한다.

실제 학습도 요청을 하나씩 만들어 서빙 경로의 재구성 결과와 대조한 뒤, 학습과 해시에 쓰는 값만 남기고 후보 출처와 원본 증빙은 바로 버린다. 모든 요청을 확인하면 원본 순서로 되돌려 학습하고 그 순서로 학습 입력 해시를 계산한다. 학습에는 모든 요청의 후보 번호와 입력 행렬이 메모리에 남으므로, 최대 메모리는 요청 수에 따라 늘어난다.

### 추천 평가의 메모리와 저장 모델 재사용

추천 평가의 파일 어댑터는 원본 요청 순서를 유지하며 기존·후보 관계표의 요청 한 쌍씩 반환한다. 평가기는 같은 쌍만 학습용 재구성 경로로 검수한 뒤 바로 네 비교 결과 파일에 기록한다. 전체 요청의 후보·입력 행렬과 재구성 결과를 동시에 쌓지 않는다. 요청·후보·입력값·정답·평가 정책·사용자 단위 신뢰구간은 유지하며, 원본 파일의 SHA-256도 마지막에 다시 확인한다. 이벤트 이력과 비교용 최소 결과는 여전히 메모리를 사용하므로 실제 환경의 최대 메모리를 다시 측정해야 한다.

저장 모델의 재개는 [평가 전용 절차](docs/SAVED_RECOMMENDATION_EVALUATION.md)를 따른다. `saved_evaluation.py`는 원 모델·명세를 보존하고 커밋된 새 평가 소스 증빙을 분리해 읽으며, 새 평가 결과만 별도 폴더에 기록한다. 기존 학습 커밋 검사는 유지하고 유한한 컨테이너 메모리 상한이 없으면 평가를 시작하지 않는다. 공용 `ConfiguredWorker`의 추천 `compare`에만 선택적으로 연결하며, 다른 학습·관계표 적재·등록·서비스 전환을 호출하지 않는다. 실제 이미지·자원 설정·평가 실행은 별도 확인한다.

## 구매 단독 실행

공용 DAG는 구매 요청의 `evaluation_period_utc`로 평가 구간을 시작 전에 고정한다. 시작은 학습 마감 정각 이후(정각 포함), 종료는 시작보다 늦어야 한다. 보고서의 평가 구간과 내부 판정에 적힌 현재·후보 버전이 이 실행에서 비교하기로 한 구간·모델과 일치해야 후보 등록 단계로 넘어간다. 구매 최소 건수는 `T-RET-02.conversion_sessions_per_label`을 보고서 생성과 판정에 동일하게 전달한다. 확률 지표가 부동소수점 오차로 0·1 경계를 1e-12 이내 벗어나면 경계값으로 맞추고, 그보다 큰 범위 오류나 NaN·무한대는 유효한 지표로 인정하지 않는다.

단독 실행은 설정의 평가 구간과 현재·후보 모델 파일의 SHA-256으로 같은 검사를 한다. 요청에도 평가 구간을 지정했다면 설정과 일치해야 한다.

ML 처리 작업에서 아래 명령을 실행한다. 소표본 시험에서 로지스틱 후보를 실제로 학습·저장하고 불러와 기존 로지스틱·저장 LightGBM·장바구니 기준과 같은 행에서 비교했다. `candidate/report.json`, `evaluation/report.json`, `decision.json`이 새 출력 폴더에 함께 생긴다.

```sh
python -m ml.retraining.conversion_trial --spec run.json --snapshot team-export --samples sample/manifest.json --output run-output
```

`run.json`에는 위의 `request`·`quality_audit`, 입력으로 내보낸 4개 파일의 `export_sha256`, `training`, `evaluation_period_utc`를 둔다. `training`에는 `training_period_utc`, `validation_period_utc`, `training_bps={"logistic":200}`, `validation_bps=200`을 넣는다. C는 구매 모델의 학습 설정값을 쓴다. `baseline_models`에는 `current.model`, 선택적인 `current.calibration`, `lightgbm.model`, `lightgbm.preprocessor`, `cart.rates`의 경로를 넣고 `baseline_sha256`의 같은 자리에 파일 해시를 넣는다. 학습과 설정 선택 구간은 고정 마감까지, 평가 구간은 마감 이후다. 실행 가능한 소표본 구성은 `tests/test_conversion_trial.py`에 있다.

구매 단독 시험은 고정된 스냅샷의 정답을 읽는다. 구매 처리 작업은 아래 입력 검사를 통과한 같은 실행의 공식 정답을 사용한다. 실제 DAG 연결은 미확인이다.

### 구매 ML 처리 작업

공통 `ConfiguredWorker`는 구매 태스크에서 `ML_CONVERSION_WORKER_FACTORY`를 처음 호출한다. `conversion_worker.py`는 기존 `conversion_trial.prepare`의 입력 검사를 재사용하고, `train_candidate`로 학습만 수행한 뒤 별도 `compare` 단계에서 기존 구매 평가기를 호출한다. 실행 명세의 `request`·품질 감사와 공통 DAG의 context가 같아야 하며, 전체 Git 커밋을 요청의 `code_version` 또는 처리 작업 이미지의 `ML_TRAINING_GIT_COMMIT`으로 제공한다. 두 값이 있으면 같아야 한다. 학습 보고서·등록 명세에 이 값을 그대로 남기므로 실제 이미지 빌드 커밋을 설정해야 한다.

| 환경변수 | 고정할 입력 |
|---|---|
| `ML_CONVERSION_WORKER_FACTORY` | `ml.retraining.conversion_worker:create_worker`. 공통 처리 작업이 구매 태스크에서 호출할 ML 생성 함수다. |
| `ML_CONVERSION_RUN_SPEC`, `ML_CONVERSION_SPEC_SHA256` | 위 `run.json`과 파일 SHA-256. `request.evaluation_period_utc`도 같은 구간을 담고, `publication.deploy_version`·`publication.feature_version`에 새 구매 배포 번호·실제 입력 정의를 적는다. |
| `ML_CONVERSION_SNAPSHOT`, `ML_CONVERSION_SAMPLES` | 같은 실행의 스냅샷 폴더와 공용 2% 표본 명세. |
| `ML_CONVERSION_TEAM_LABELS`, `ML_CONVERSION_CONFIRMATIONS` | 원본 예측별 정답 Parquet와 별도 정답 사용 가능 시각 기록. Parquet에 확정 시각이 있으면 뒤 항목은 생략한다. |
| `ML_CONVERSION_VISIT_CLOSE_BASIS` | 기본 `first_closed_second`. 원본이 30분 경계 자체를 기록하면 `deadline`을 명시한다. |
| `ML_RETRAINING_OUTPUT_ROOT` | 공통 태스크가 읽는 절대 경로. `run_id/conversion_model/`에 입력 검사·후보·비교·등록 명세를 저장한다. |
| `ML_CONVERSION_VALIDATION_FACTORY` | 실제 구매 피처 정의와 후보별 서비스 검수 결과를 반환하는 ML 확인 어댑터. `live_feature_version(context)`, `serving_validation_passed(context, candidate, registration)`을 제공한다. 없거나 미확인이면 교체를 보류한다. |

`training_input`은 정답 원본과 확정 시각, 스냅샷·Delta 버전·공용 표본 해시를 대조하고 `trained=false`, `published=false`인 입력 검사 기록을 남긴다. 준비 이후 입력·현재 모델·커밋 값·후보 파일이 바뀌면 중단한다. 소스 파일 내용을 직접 검사하는 것은 아니므로 실행 이미지의 실제 커밋 값을 제공해야 한다. 후보 모델·보고서·파일 명세는 같은 폴더로 한 번에 공개하고, 비교 보고서와 내용 해시는 단일 JSON으로 원자 공개한다. 저장 직후 응답을 잃어도 완료된 동일 실행의 재시도는 파일을 검수해 학습·비교를 재사용한다. `comparison.json`의 `evaluation_rows_sha256`과 `candidate_model_sha256`은 현재 평가 행과 후보 파일 해시가 같아야 한다. 누락·불일치하는 과거 비교 결과는 덮어쓰거나 재사용하지 않는다. 저장 완료 전 중단된 학습의 이어 학습은 제공하지 않으며, 손상된 공개 결과를 자동으로 덮어쓰지 않는다.

평가 보고서의 현재·후보 번호는 실제 비교 파일 해시와 구분한 배포 버전으로 공통 재학습 계약에 연결한다. 판정이 `candidate`일 때만 기존 `register_trial(shared=True)`을 호출하며 `production`이 바뀌지 않았는지 확인한다. 현재 서비스 버전과 피처 정의는 기존 인프라 게시기를 통해 읽는다. S3 현재 버전 게시·공유 잠금·복구는 인프라가 맡는다.

`python -B -m unittest ml.retraining.tests.test_conversion_worker ml.retraining.tests.test_conversion_truth_input`은 합성 자료와 저장된 가상 모델을 사용하며 학습·외부 등록을 모의한다. 실제 정답과 스냅샷 대조, 정상 실행과 품질 실패 시 중단은 공용 DAG에서 별도로 확인한다.

구매 처리 작업은 기존 구매 학습·평가 코드를 재사용한다. 정답 Parquet 입력과 미확정 세션 처리를 담당하며 DAG와 정답 생성, 게시에는 기존 공용 구현을 사용한다.

### 예측별 정답표로 구매 학습 입력 확인

구매 정답표의 Parquet 내보내기를 받으면 구매 스냅샷의 `truth.jsonl`을 다음 명령으로 만든다. 같은 실행의 `snapshot.json`, `observations.jsonl`, `visits.jsonl`을 준비하고 `snapshot.json`에는 실제 스냅샷 ID와 입력 Delta 버전을 기록한다.

```sh
python -m ml.conversion_model.data_prep.import_prediction_truth --labels labels.parquet --run-id REPLAY_ID --snapshot-id SNAPSHOT_ID --confirmations times.jsonl --visit-close-basis first_closed_second --out team-export/truth.jsonl
python -m ml.retraining.conversion_trial --spec run.json --snapshot team-export --samples sample/manifest.json --team-labels labels.parquet --confirmations times.jsonl --visit-close-basis first_closed_second --check-inputs
```

`request.run_id`는 학습 작업 번호이고 `request.replay_run_id`에는 정답표의 `REPLAY_ID`를 넣는다. `export_sha256`은 변환 완료 후 스냅샷 4개 파일로 고정한다. Parquet에 실제 정답 확정 시각 `confirmed_at_utc`가 있으면 두 명령에서 `--confirmations`를 생략한다. 세션 종료 시각만 있는 `final` 행은 별도 확정 기록이 도착할 때까지 대기 상태로 집계한다.

두 명령에서 원본 작성기가 기록한 종료 시각 기준을 동일하게 지정한다. 초 단위 재생 작성기(`session_gap_boundary=over`)는 마지막 행동이 10:00:00이면 `visit_closed_at=10:30:01`을 기록한다. 두 번째 명령의 `--check-inputs` 단계에서는 `first_closed_second`를 지정했을 때 같은 출처·실행·세션·사용자의 `visits.jsonl.ended_at_utc`가 정확히 10:30:00인지 검사한다. 첫 변환 명령은 세션표를 읽지 않으므로 이 대조를 대신하지 않는다. 별도의 정답 확정 시각은 10:30:01부터 유효하다. 원본이 마지막 행동+30분을 기록하는 형식이면 기본값 `deadline`을 쓴다. 이때 두 표의 종료 시각이 정확히 같아야 하고 정답은 이 시각보다 뒤에 확정되어야 한다. `verified_final_visit_closes`는 종료 시각을 대조한 원본 `final` 행 수다.

`--check-inputs`는 원본에서 변환한 정답의 SHA-256을 고정한 스냅샷과 대조하고 같은 재생 실행 안에서 학습·검증·평가에 사용할 행 수와 정답 상태별 건수를 출력한다. 출력의 `trained`와 `published`는 모두 `false`다. 학습 단계에 이 입력을 이어 쓸 때는 동일한 인자에서 `--check-inputs`를 `--output run-output`으로 바꾼다. 실제 정답표와 공통 DAG의 태스크 실행은 배포 환경에서 별도로 확인한다.


학습 전 검사는 정답 Parquet에 snapshot_id·fixture_only 열을 필수로 요구한다. 대상 replay_run_id 행 모두가 요청의 snapshot_id와 같고 fixture_only가 JSON 불리언 false에 해당해야 한다. 누락·NULL·다른 스냅샷·시험 전용 true는 학습 전에 중단한다. 다른 재생 실행의 행은 대상에서 제외한다. 변환 중 거부되면 truth.jsonl 일부를 게시하지 않는다.

현재 데이터 출력의 complete_before_utc는 처리 완료 경계이며 정답이 실제 사용 가능해진 시각을 대신하지 않는다. confirmed_at_utc 또는 같은 실행·예측·세션·사용자의 검증된 confirmations가 없으면 final도 pending으로 남긴다. 별도 `times.jsonl`의 대상 재생 실행 행도 `fixture_only=false`와 요청한 `snapshot_id`가 필수다. `false`는 JSON 불리언이며 숫자 `0`·문자열·누락·NULL은 허용하지 않는다. 다른 재생 실행 행은 정답 Parquet와 동일하게 제외한다. 잘못된 행이 하나라도 있으면 정답 일부를 게시하지 않고 중단한다. 사용 가능한 두 정답 집합이 부족하면 학습을 중단하며 임의 시각을 생성하지 않는다. ML_CONVERSION_CONFIRMATIONS에는 확보한 실제 기록만 지정한다.

최근 행동 중 일부에만 세션 순번 `seq`가 있으면 기존 공용 입력 검증기가 해당 예측 행의 로지스틱 입력을 잘못된 값으로 집계한다. 정상 행 처리는 계속하고, 이 행은 로지스틱 학습·검증과 모든 모델의 공통 비교에서 제외한다. `training_input.model_input_issues`에 학습·검증·평가 구간별 `logistic:invalid_actions` 등 실제 입력 오류 건수를 남긴다. 정상 순번의 첫 예측·첫 쿠폰 대상 선택 규칙은 유지한다.

### 구매 성능 비교와 마감 판정

구매 비교는 같은 평가 행·정답에서 현재 로지스틱 모델·새 로지스틱 후보·저장된 비교용 LightGBM·장바구니 기준을 평가한다. 세션별 같은 가중치의 AP·브라이어와 첫 쿠폰 대상 결과를 보고한다. LightGBM·장바구니는 비교 보고 대상이고 후보 교체는 현재 서비스 로지스틱 대비 판정한다. 특정 고정 입력의 구매 확률 하나로 성능을 판단하지 않는다.

구매 판정은 실행에 고정한 [공통 설정](targets.json)의 T-RET-02·T-RET-04를 읽는다. 구매·미구매 각각 100세션 이상, AP 최소 0.01 개선, 브라이어 증가 허용 0이 기본값이다. AP 차이의 사용자 재표집 95% 신뢰구간 하한도 0보다 커야 한다. 평가 구간은 정확히 3일이고 세 날짜 모두 자료가 있어야 한다.

성능 미달은 keep, 자료·평가 날짜·불확실성 조건 미달은 defer로 처리한다. 두 경우에는 후보 등록을 호출하지 않고 현재 모델을 유지한다. candidate 판정도 실제 서비스 검수와 기존 인프라 게시 절차를 거쳐야 하며 즉시 배포 승인이 아니다. 현재 소스의 단위 시험으로 이 분기를 검증했으며 실제 성능·공통 DAG 완료를 증명한 것은 아니다.

실제 통합 검증에는 같은 실행의 예측별 정답표를 읽고 공통 DAG에서 통과·탈락 두 사례를 끝까지 실행한 로그가 필요하다. 로컬 시험 결과만으로 성능 향상이나 서비스 교체를 판단하지 않는다.

## 검증과 실제 연결 범위

`tests/test_publishing_contract.py`는 실제 인프라의 `PublishingWorker`를 읽어 후보 정리 콜백·게시 재시도·복원 후 재교체 방지를 대조한다. 외부 DB·등록 서버·HTTP와 Airflow 실행기는 모의하므로 이 시험 통과를 공용 Airflow 또는 실제 서비스 검증으로 보고하지 않는다. 실제 환경의 강제 종료 후 잠금 해제와 상태 전환은 공용 DAG에서 확인한다.

`tests/test_steps.py`가 마감·표본·세 가지 추천 판정·구매 판정을 검사한다. `tests/test_cutoff_claims.py`는 모의 S3에 실제 `put_once`를 호출해 마감 중복·입력 변경·재시도·동시 기록을 검사한다. 실제 S3의 영속성·권한은 별도 확인이 필요하다.

마감 기록 시험에는 실제 ML 파일 입력 어댑터에서 `gate`·`prepare`까지 재생 식별자를 전달하는 정상·불일치 사례도 포함한다. 시험용 임시 파일과 모의 S3만 사용하므로 실제 입력·Airflow·S3 검증 결과로 사용하지 않는다.

`tests/airflow_fixture.py`는 임시 Airflow 메타데이터 DB와 가상 처리 작업을 사용하며, `claim_cutoff=synthetic_cutoff_claim`으로 마감 기록의 외부 호출을 모의한다. Linux에서 메타데이터 DB 초기화 후 `ML_TEST_RESULT`를 새 결과 경로로 지정하고 이 파일을 실행하면 각 DAG 상태와 태스크 상태, 최종 판정을 저장한다. 마감 기록의 영속성을 검증하는 시험이 아니며 운영 스케줄러에 등록할 대상에서 제외한다.

로컬 시험에서 품질 판정 코드에 가상의 검사 결과를 넣고 감사 행 저장을 모의해 두 모델의 첫 태스크까지 대조했다. 정상 2건은 통과했고 검사 누락·중복·규칙 위반·실행 오류 8건은 차단됐다. 공용 DAG에서는 실제 감사 행이 같은 실행·스냅샷에 연결되고 실패 시 하위 학습이 시작되지 않는지 공용 DAG로 확인한다. 전체 소요 시간도 실제 정답 대기, 배치 정지, 두 모델 등록과 최종 버전 확인까지 같은 실행 번호에서 측정해야 판정할 수 있다.

로컬 Linux Airflow 3.4.0에서 LightGBM 4.7.0을 별도 Python 프로세스로 실행했다. 가상 입력 40개 요청으로 학습하고 12개 요청으로 조기종료를 확인했다. 학습 때와 저장 후 다시 읽었을 때 점수가 같았다. 이후 별도 사용자 4명의 구매 정답이 있는 요청 4개로 세 가지 비교를 실행했고, 최소 100건 조건에서 보류됐다. 실제 모델 등록·전환과 재생 정답 대기를 포함한 시간은 배포 환경에서 확인한다.

가상 시험을 재현할 때는 [시험 실행 코드](tests/airflow_fixture.py)의 환경변수 정의에 따라 빈 결과 경로와 별도 Python 실행 파일을 지정한다. 품질 감사·상품 관계 테이블 제공·외부 게시 신호는 모의한다.

### 구현 범위와 추가 검사

`ml/`은 입력 변환, 구매·추천의 기존 학습기와 평가기 호출, 후보 등록 연결을 담당한다. 데이터 생성·인프라·DB 스키마는 기존 공용 구현을 사용한다.

등록 패키지 목록 하나만으로 전체 워커를 구성할 수 없다. 위의 워커 빌드 절차를 따르고 추천 처리에 필요한 모듈도 확인한다.

```sh
python -c "import numpy, scipy, lightgbm, psutil, pyarrow.parquet, psycopg, mlflow, boto3"
python -m pip check
```

전체 저장소 루트에서 기존 ML 처리 작업의 Python 경로에 `data-pipeline/`을 포함하고 다음 명령을 실행한다.

```sh
python -B -m unittest discover -s ml/retraining/tests -p "test_*.py"
```

공용 자료를 사용한 두 모델의 학습·평가, 실제 스케줄과 감사 행 연결, 구매 정답표 대조는 별도 통합 검증이 필요하다.

시험은 가상 요청으로 실제 소규모 상품 관계 테이블·LightGBM을 생성하고 재로딩하며 DB와 MLflow·S3 호출은 모의한다. 중단·동시 실행, 관계 내용은 같고 입력 시각은 다른 경우, 두 브라우저·자정·구매 직후 요청과 기존 계산의 일치를 검사한다. 운영 데이터로 재학습하거나 모델 등록·배포를 수행하는 시험은 아니다. 실제 처리 작업의 전체 처리 시간·최대 메모리와 처리 시간 목표 달성 여부는 실제 입력 연결 후 확인한다.


### JSONL 입력의 미확정 세션과 동시각 순서

정상적인 `pending/visit_not_found`는 학습 정답으로 사용하지 않고 미확정으로 집계한다. 실행·출처·사용자 식별자가 충돌하거나 잘못된 확정값이 섞이면 실패한다. 검증된 행동 목록의 마지막 세션 순번 `seq`를 평가 행에 전달해, 시각과 원본 순번이 같은 예측도 첫 예측과 첫 쿠폰 대상이 입력 행 순서에 따라 바뀌지 않게 한다. 행동 일부에만 `seq`가 있는 행은 입력 오류로 집계해 제외하고 정상 행 처리는 계속한다. 정상으로 분류된 평가 행의 시각·원본 순서가 같아 전체 순서를 확정할 수 없으면 평가를 중단한다. 이 처리는 JSONL 학습·평가 연결이며, 공식 Parquet 모델을 다시 학습하거나 현재 서비스 모델을 바꾸는 작업은 아니다.

### ML 태스크 메모리 기록

기존 `ML_RETRAINING_OUTPUT_ROOT`가 있으면 두 모델의 prepare·train·compare·register·apply와 추천 relations가 실행 중 메모리를 읽는다. 기록은 `<결과 루트>/<run_id>/<model>/resources/<단계>-<고유값>.json`과 같은 태스크 로그의 `ML_RESOURCE_RECORD`에 남는다. 실행·재생·스냅샷·단계·Airflow 실행/태스크/시도 번호·이미지 커밋·UTC 시작/종료·결과를 함께 기록한다. 새 라이브러리나 공용 배포 설정은 추가하지 않는다.

Linux의 `process_peak_rss_bytes`는 해당 프로세스 수명 동안의 최대 RSS이고, cgroup v2의 `cgroup_peak_bytes`는 해당 프로세스가 속한 cgroup 수명 동안의 최대 사용량이다. 둘을 같은 지표로 합치거나 단계의 순수 추가 사용량으로 해석하지 않는다. 전후 값을 모두 보존하며, 같은 프로세스·컨테이너가 재사용되면 이전 단계의 최고값이 포함될 수 있다. 지원되지 않는 카운터는 null과 오류로 남긴다. 무제한인 `memory.max`도 null이며 0 제한이 아니다. 카운터를 초기화하거나 자식 프로세스의 최고값을 더하지 않는다.

기록 저장 실패는 학습·판정·게시의 반환값이나 원래 예외를 바꾸지 않는다. 강제 종료·OOM 등으로 기록이 없으면 측정 누락이며 사용량 0이 아니다. 다시 시도하면 이전 기록을 덮어쓰지 않는다. 자원 기록의 완전성은 실제 실행·시도별로 따로 검수한다.

같은 UTC 구간의 기존 Prometheus 파드 working set·노드 전체/가용 메모리·재시작 기록을 대조해 서비스 동시 실행 여부를 판단한다. working set의 구간 최고값은 표본 최고값이므로 커널의 누적 최대값과 구분한다. 두 모델이나 여러 단계가 직렬로 실행됐을 때 개별 최고값을 합산하지 않는다. 서비스 용량 판정에 새로운 임의 기준값을 추가하지 않는다.

이 기능은 실제 태스크가 실행될 때만 기록한다. 소스 검수·카운터 조회 시험만으로 실제 재학습의 최대 메모리나 처리 시간 목표 달성을 보고하지 않는다. 전체 시연 시간은 예정 시작·대기·최종 버전 확인 증빙으로 별도 계산한다. 이 변경을 배포하려면 필요한 ML 보완을 병합한 최종 커밋으로 워커 이미지를 만들어야 한다.

### 공통 요청과 모델별 고정 공식 입력 연결

공식 공용 2%의 고정 과거 입력은 공용 품질 관문·입력 준비를 먼저 검수한다. 검사 결과를 실제 구매 `ConversionWorker.training_input`과 `conversion_trial --check-inputs`에 연결한다. 두 진입점은 같은 `conversion_trial.prepare`를 사용하며, 입력 검사에서는 학습·점수 계산·등록·게시를 호출하지 않는다. 구매 워커는 입력·원본 정답 재생 ID·현재 모델·게시 명세 검사를 모두 마친 뒤 실행 결과 폴더의 `input-check.json`에 `worker_quality_gate_checked=true`, `ready_for_worker=true`, `check_scope=ml_worker_input_only`를 남긴다. 원본 준비 명세의 false 표시는 덮어쓰지 않는다. 이 결과는 해당 프로세스의 ML 입력 관문 통과이며 실제 Airflow 통과나 학습 완료를 뜻하지 않는다.

#### 같은 공통 요청에서 두 모델의 명세 선택

공통 DAG의 기존 `model_request`는 공통 요청에서 `models`를 빼고 모델명과 모델별 `current_version`·`evaluation_period_utc`·`code_version`만 합친다. 이 인터페이스를 변경하지 않는다. 공통 요청에는 구매 전용 `frozen_input`이나 ML 내부의 `ml_input_binding`을 넣지 않는다.

ML `airflow_tasks.gate`는 `model_inputs.model_run_inputs`로 공통 요청·감사를 먼저 검사한다. 이후 기존 환경변수의 모델별 명세 경로·SHA-256을 확인해 필요한 고정 입력만 연결한다.

| 모델 | 고정 명세 설정 | ML 연결 |
|---|---|---|
| 구매 | `ML_CONVERSION_RUN_SPEC`·`ML_CONVERSION_SPEC_SHA256` | 검증한 실행 명세의 `audited-official-purchase-v1` 출처와 원래 정답 재생 ID를 유지 |
| 추천 | `ML_RECOMMENDATION_INPUT_MANIFEST`·`ML_RECOMMENDATION_INPUT_SHA256` | 공식 Parquet 명세를 `audited-official-recommendation-v1` 출처로 연결하고 `fixed_official` 평가 모드·명세 해시를 고정 |

두 모델은 같은 바깥 실행 ID·재생 ID(제공 시)·스냅샷·실제 표 버전·감사를 유지한다. 안쪽에는 각 모델이 실제 읽는 공식 파일 해시·품질 증빙을 남긴다. 공통 고정 입력 요청에는 학습·검증·평가의 UTC 구간을 제공하고, 모델별 명세와 모델·모드·표본·현재 버전·코드·마감·구간이 다르면 거부한다. 구매 고정 명세에 기록된 실행 ID도 공통 실행과 같아야 한다.

`ml_input_binding`은 ML 태스크 간 전달하는 내부 검증 기록이다. 원래 공통 요청·감사와 모델별 명세 참조를 보관하며, 워커와 재시도에서 같은 문맥을 재구성해 전체 값이 같은지 확인한다. 이벤트·정답·공용 DAG 요청 계약에 추가하는 필드가 아니다. 한쪽 설정만 있거나 파일 해시·문맥이 달라지면 중단한다. 고정 입력을 지정하지 않은 기존 재생 경로는 유지한다.

일반 Delta 재생은 기존 S3 감사 계약을 따른다. 공식 Parquet를 직접 쓰는 요청은 `load_quality_audit`가 실제 파일의 품질 증빙을 검사한 결과를 사용한다. 가상의 S3 감사 행이나 Delta 버전으로 대체하지 않는다. 로컬에서 `model_request`와 ML 입력 검사를 함께 시험해도 공용 Airflow 실행은 별도로 확인한다.

고정 입력 예시의 UTC 구간은 시작 포함·종료 제외다. 학습은 2019-11-01부터 11-21까지, 검증은 11-21부터 11-27까지, 평가는 11-27부터 11-30까지다. 날짜는 실행 명세에서 받으며 운영 코드에 고정하지 않는다. 구매 평가는 3일이다. [판정 설정](targets.json)의 T-RET-02는 구매·미구매 각각 100세션, 구매 정답이 있는 추천 요청 100건을 요구한다.

#### 기존 예측별 정답과 공식 Parquet의 구분

| 경로 | 입력 검사와 식별자 |
|---|---|
| 기존 API 예측·정답 | 실제 실행·스냅샷·Delta 표 버전, 예측별 정답 Parquet·확정 시각·원래 JSONL 입력을 대조. 기존 `fixture_only`, 스냅샷 일치·행 순서 검사 유지 |
| 고정 공식 Parquet | `mode=demo`, `input_format=official-parquet-quality-v1`을 명시하고 실제 공용 검사 결과·검사기 버전·원본 SHA-256·공식 명단·날짜 범위를 대조. Delta 버전을 만들어 채우지 않음 |

구매 `frozen_input`은 명시적인 구매 demo 실행에서만 허용한다. 형식은 `audited-official-purchase-v1`이며 다음 값을 갖는다.

| 필드 | 내용 |
|---|---|
| `request` | 학습할 실제 과거 자료의 요청. 원래 정답의 `replay_run_id`를 보존. 중첩 `frozen_input` 금지 |
| `quality_audit` | 그 출처 요청에 맞는 감사. Delta 출처는 원래 Delta 감사, 공식 Parquet는 실제 검사 결과 명세와 재대조한 요약 |
| `official_manifest` | 공식 배포 명세의 path·sha256. 명세의 사용자 Parquet와 공용 표본의 전체 사용자 집합을 대조 |
| `current_training` | 현재 공식 구매 모델의 학습 기록 path·sha256. 모델 해시 일치와 평가 이전 학습·검증 종료를 확인 |

추천의 고정 출처는 demo의 `audited-official-recommendation-v1`이며 `request`·`quality_audit`·`manifest`(추천 명세 path·sha256)를 갖는다. 구매 정답용 재생 ID나 구매 학습 기록을 추천에 복사하지 않는다. 추천 후보·입력 계산은 기존 명세의 경로를 그대로 사용한다.

고정 Parquet의 안쪽 요청에는 `source_files`(원본 파일명→SHA-256), `quality_receipt`(실제 검사 명세 path·sha256), `training_period_utc`, `validation_period_utc`, `evaluation_period_utc`를 넣는다. `snapshot_id`는 파일 집합의 내용 식별자 `parquet-…`이며, 원본 스냅샷이나 Delta 표 버전을 바꾸는 값이 아니다. `delta_versions`는 실제 Delta 출처에만 사용한다.

바깥 요청·감사는 공통 실행, 안쪽 요청·감사는 학습할 실제 자료를 가리킨다. 두 요청의 모델·모드·코드·표본·현재 모델 버전·학습 마감·평가 구간은 같아야 한다. Parquet의 학습·검증 구간도 준비본과 맞아야 한다. 두 감사 모두 검사하며 어느 하나를 생략하지 않는다. 바깥 실행이 Delta여도 안쪽 Parquet에 그 Delta 값을 복사하지 않는다.

선정 증빙의 `frozen_source`에 원본 파일 해시·품질 검사 결과·공식 명단 근거·제공 정답의 원래 재생 ID를 보존한다. 바깥 식별자는 공통 실행의 연결용이다. 실행에 `replay_run_id`가 없으면 새 ID를 만들지 않고 안쪽 원래 정답 ID만 남긴다.

#### 공식 과거 행동·제공 세션 정답

`ml.retraining.official_inputs`와 `parquet_quality`가 선행한다. 실행 명세에 다음 값을 추가한다.

```json
{
  "official_preparation": {
    "source_spec": {"path": "<공식 원본·제공 세션 정답·구간 명세>", "sha256": "<SHA-256>"},
    "preparation": {"path": "<준비폴더>/preparation.json", "sha256": "<SHA-256>"}
  }
}
```

`ML_CONVERSION_SNAPSHOT`은 준비 명세 폴더, `ML_CONVERSION_SAMPLES`는 명세가 참조하는 공식 표본 파일이다. 이 경로에서는 `ML_CONVERSION_TEAM_LABELS`와 `ML_CONVERSION_CONFIRMATIONS`를 지정하지 않는다. 하나라도 섞으면 거부한다. Parquet 품질 계약을 기존 API 정답 경로에 끼워 넣어 검사를 완화할 수 없다.

원본을 다시 읽어 모든 준비 행의 값·순서·제공 정답·확정 시각과 파일 해시를 확인한다. 원본 행동 ID와 원래 세션 순서를 유지하며 `row_origin=official_event_anchor_with_supplied_session_truth`를 증빙에 남긴다. 종료 정각 이후 확정된 정답·구매 이후 행동 제외, 가격 0 결측, 브랜드·카테고리 unknown 규칙은 바꾸지 않는다.

```shell
python -m ml.retraining.conversion_trial --spec <구매_실행명세.json> --snapshot <준비폴더> --samples <공식_표본명세.json> --check-inputs
```

`ConversionWorker.training_input`은 같은 준비 경로를 실행한 뒤 `input-check.json`, `selection.json`, `input-files.json`을 저장한다. 후보 폴더를 만들거나 모델을 학습하지 않는다. 원본·검사 보고서·명단·준비 행이 바뀌면 단계 경계에서 다시 거부한다.

기존 API 경로는 `--snapshot <JSONL묶음> --team-labels <실제예측정답> --confirmations <실제확정시각> --visit-close-basis first_closed_second --check-inputs`를 유지한다. 실제 예측·정답을 공식 세션 결과로 바꾸지 않는다.

#### 등록 명세와 실제 실행

등록 준비의 `dataset_version`은 실제 학습 출처의 내용 식별자다. Delta 출처의 `input_tables`는 실제 표 버전, Parquet 출처의 `input_tables`는 실제 원본 파일명→SHA-256이다. 기존 ML 등록 검사는 두 형식을 이미 허용한다. Parquet에는 `input_format`과 `quality_receipt`도 남기고 리허설의 Delta 값으로 대체하지 않는다. 실제 등록은 별도 승인 작업이다.

독립 검수에는 실행 대상 커밋과 일치하는 소스를 사용한다. 다른 로컬 변경은 검수 경로에 포함하지 않는다. 실제 워커의 이미지와 실행 커밋은 별도로 대조한다.

실행 자료를 옮길 때 원본·모델 바이트는 유지한다. 품질 명세가 참조하는 원본과 모든 검사 JSON의 경로를 실제 태스크 경로로 맞춘 뒤, 경로를 바꾼 명세의 SHA-256과 상위 실행 명세 해시를 다시 확정한다. 로컬 Windows 경로와 입력 검수용 실행·후보 번호를 그대로 운영 설정에 넣지 않는다.

공통 DAG의 품질 감사 읽기·접속 설정·잠금·게시·복구는 기존 구현을 호출한다. 로컬 워커 입력 검수와 실제 공용 Airflow의 통과·탈락·최대 메모리 검증을 구분한다.

자료 기간이 부족한 입력은 학습에 섞지 않는다. 학습 전 자료 부족으로 요청이 거부되는 경우와 학습된 후보의 평가 건수가 모자라 `defer`가 되는 경우를 구분한다.
