# Airflow 실행 안내

공용 Airflow는 [Kustomize 설정](../../../infra/srcs/kubernetes/airflow/kustomization.yaml)에서 Python 파일 세 개를 하나의 `airflow-dag` ConfigMap으로 만든다. 저장소 루트에서 `kubectl kustomize infra/srcs/kubernetes/airflow`로 배포 결과를 미리 확인한다. 변경 전의 `dag.yaml` 단독 적용 절차는 사용하지 않는다.

| DAG | 시작 조건 | 담당 작업 |
|---|---|---|
| [replay_automation](../../../infra/srcs/kubernetes/airflow/dags/replay_automation.py) | 최초 정지, 활성화 후 1분마다 확인 | 재생 데이터의 날짜 경계 일 배치와 학습 마감 판단 |
| [common_model_retraining](../../../infra/srcs/kubernetes/airflow/dags/common_model_retraining.py) | 검사를 통과한 마감별 요청 또는 승인된 수동 요청 | 구매·추천 입력 대조, 학습, 평가, 등록, 교체와 복구 |
| [performance_decline_retraining](../../../infra/srcs/kubernetes/airflow/dags/common_model_retraining.py) | 최초 정지, ML 제출 시 실행 | 성능 하락과 마감별 입력 검증 후 공통 DAG 호출 |
| [rustfs_d_backup_daily](../../../infra/srcs/kubernetes/airflow/dags/rustfs_d_backup_daily.py) | 최초 정지, 활성화 후 한국 시각 자정 | RustFS 백업과 검증 |

공용 스케줄러는 전체 태스크를 최대 2개까지 실행한다. 공통 학습 DAG는 실행 1개, 태스크 1개로 제한한다. 장시간 학습 중에도 재생을 확인할 자리가 생기지만 백업 등 다른 작업이 함께 실행되면 지연될 수 있다.

## 공용 재학습 인증과 재시도

[공통 DAG](../../../infra/srcs/kubernetes/airflow/dags/common_model_retraining.py)는 KubernetesExecutor에서만 태스크별 파드 설정을 추가한다. [기본 작업 파드](../../../infra/srcs/kubernetes/airflow/executor.yaml)의 `airflow-model-access`는 유지한다. 두 모델의 `register`와 `apply`에만 `mlflow-env`의 `AWS_ACCESS_KEY_ID`와 `AWS_SECRET_ACCESS_KEY` 두 키를 명시적으로 참조한다. 이 Secret 전체를 불러오지 않는다. 기존 `pod_override`가 있으면 덮어쓰지 않고 파싱을 중단한다.

| 대상 | 최대 재시도 | 간격 |
|---|---:|---:|
| 추천 관계표 적재 `rec_model.relations` | 2회 | 45초 |
| 두 모델의 `register` 등록 | 2회 | 45초 |
| 두 모델의 `apply` 게시·복구 | 2회 | 10초 |
| [일 배치](replay.md#실패와-재시도)에서 확인한 일시적 장애 | 2회 | 45초 |

추천 관계표 적재와 두 모델의 등록은 [ML 오류 분류](../../../ml/retraining/retry_policy.py)에서 일시적인 연결 오류로 판정한 경우에만 최초 시도 후 최대 2회 더 실행한다. Patroni 리더 잠금 만료 시간(30초)과 HAProxy의 정상 노드 확인 시간을 고려해 45초 간격을 둔다. 입력·품질 검사 실패와 인증·권한 오류는 즉시 중단한다. 등록 재시도는 같은 실행 ID와 후보를 사용하며, 기존 등록 기록을 대조해 중복 등록을 방지한다.

게시·복구는 [기존 apply 처리](../../../ml/retraining/airflow_tasks.py)를 따른다. 일 배치의 대기와 재시도 횟수는 `close_day` 내부에서 관리한다.

## 공용 재학습 요청

[자동 실행 설정과 복구 절차](replay.md)에서 워커 이미지, SSH, Redis, 마감별 입력 파일과 필수 설정을 확인한다. [ML 워커 안내](../../../ml/retraining/README.md)와 [공통 DAG](../../retraining_dag.py)의 계약은 다음과 같다.

- `replay_run_id`는 재생 전체의 ID다. `run_id`는 학습 마감마다 새로 정하며 Airflow 공통 학습 DAG의 실행 ID, 입력 폴더 이름, 감사 행의 실행 ID와 일치한다. 폴링 DAG에는 Airflow가 부여한 별도의 실행 ID가 있다.
- [품질 게시기](../../quality_publication.py)가 저장한 감사의 `run_id`, `snapshot_id`, `attempt`, `delta_versions`를 요청과 대조한다. 요청의 `audit_attempt`는 감사의 `attempt`와 같은 양의 정수다. 재생 일 배치의 일별 보고서와 마감별 학습 감사는 별개의 파일이다.
- 두 모델의 `prepare`가 모두 성공해야 구매 학습과 추천 관계표 적재가 시작된다. 후보 해제·모델 게시에는 `MODEL_BUCKET`, `MODEL_PREFIX`, `MLFLOW_TRACKING_URI`, S3 인증, PostgreSQL 잠금 및 추천 관계표 검사용 `REC_POSTGRES_DSN`이 필요하다.
- 수동 검증은 자동화가 같은 마감을 처리하지 않는 환경에서 승인된 요청 파일을 사용한다. `RUN_ID`는 해당 파일의 `run_id`다. 이미 등록된 실행을 복구할 때는 기존 태스크를 재시도한다.

```sh
airflow dags trigger common_model_retraining --run-id "$RUN_ID" --conf "$(cat request.json)"
```

## 서빙 확인

`MODEL_VERSION_API`는 팀 서빙 서비스의 기본 주소다. `MODEL_VERSION_TOKEN_FILE`의 토큰으로 `/internal/model-version/{rec_model|conversion_model}`을 조회한다. 교체와 복구 모두 API의 배포 버전·묶음 SHA-256, 현재 버전 파일, MLflow `production`의 버전과 태그를 대조한다.

API가 이전 버전을 사용하거나 일시적으로 503을 반환하면 `MODEL_VERSION_WAIT_SECONDS`(기본 30초) 동안 `MODEL_VERSION_POLL_SECONDS`(기본 1초) 간격으로 확인한다. 인증 오류나 다른 묶음의 체크섬은 성공으로 처리하지 않는다. 복구 후 API가 기존 모델을 확인해야 `rolled_back`으로 끝난다. [로컬 검증 API](../../version_api.py)는 별도의 합성 모델 시험용이다.

## 버전 교체와 복구

아래 명령은 모델 등록이 완료된 작업자 환경에서 실행한다. `--expected-current`는 API가 읽어야 할 기존 배포 버전이며, 첫 배포에는 `empty`를 쓴다. `--live-feature`는 현재 실시간 피처 정의다. [공통 게시기](../../model_versions.py)

```sh
python -m mlops.model_versions promote --model rec_model --run-id "$RUN_ID" --trial-id "$TRIAL_ID" --expected-current "$OLD_VERSION" --live-feature "$FEATURE_VERSION"
python -m mlops.model_versions rollback --model rec_model --run-id "$RUN_ID" --expected-current "$NEW_VERSION" --live-feature "$FEATURE_VERSION"
python -m mlops.model_versions reconcile --model rec_model --run-id "$REPAIR_ID" --expected-current "$ACTIVE_VERSION"
```

게시기는 직전 파일을 보존하고 원본 ETag 조건으로 현재 파일을 쓴다. 쓰기에 성공한 파일을 다시 읽은 후 MLflow `production` 별칭을 맞춘다. 별칭 호출 실패나 응답 유실 때에는 같은 인자로 재시도하거나 `reconcile`로 현재 파일에 맞춘다. 두 저장소를 갱신하는 사이에는 일시적으로 다른 버전을 볼 수 있다. apply는 10초 간격으로 최대 두 번 재시도한다. 후보 등록·교체·복구 작업자는 모두 같은 PostgreSQL DB의 세션 잠금을 사용한다. 작업자 연결이 끊기면 PostgreSQL이 잠금을 해제한다. 전환 시 기존 S3 잠금을 쓰는 작업자를 모두 종료한 뒤 새 버전을 함께 배포한다. 실행 종료 시 해당 실행의 후보만 해제한다.

## 단일 파드 템플릿 시험

추천·구매 전환 모델이 공통 DAG에 모델 이름과 재생 데이터 마감 시각을 전달하는지 확인한다. DAG와 단일 파드 배포 설정은 [template.yaml](template.yaml)에 있다. 검증용 실행 이력과 로그는 컨테이너를 교체하면 초기화된다.

대상 Kubernetes 노드에서 `final-project/airflow:3.4.0-ubuntu24.04` 이미지를 사용할 수 있어야 한다. 해당 클러스터의 kubectl 컨텍스트를 선택한 뒤 MLO 저장소 루트에서 실행한다.

```sh
kubectl apply -f mlops/deploy/airflow/template.yaml
kubectl rollout status deployment/airflow-template
kubectl port-forward deployment/airflow-template 8080:8080
```

[로컬 Airflow 화면](http://127.0.0.1:8080)에서 `common_model_template`을 수동 실행한다. `model`에는 `recommendation` 또는 `purchase_conversion`을, `cutoff_utc`에는 시간대가 포함된 마감 시각(예: `2019-11-08T00:00:00Z`)을 넣는다. `record_training_window` 태스크가 성공하면 XCom에서 모델 이름과 UTC로 정규화된 마감 시각을 확인할 수 있다.

## 과거 로컬 검증 기록

아래 결과는 당시의 합성 시험 기록이다. 공용 환경의 현재 배포 상태와 #303 검증은 [재생 자동 실행 안내](replay.md)에서 구분해 확인한다.

### 2026-12-01 로컬 통합 검증

격리된 RustFS·MLflow 3.18.0·PostgreSQL과 HTTP 서비스에서 합성 모델을 실제로 등록하고 로딩했다. 추천은 LightGBM, 구매는 로지스틱 모델이다. 각 행마다 현재 파일, API 응답, MLflow 배포 버전과 묶음 SHA-256을 대조했다.

| 시나리오 | 구매 API 배포 버전 | 추천 API 배포 버전 | MLflow production 숫자 버전 |
|---|---|---|---|
| 오래된 ETag로 PUT, 실제 HTTP 412 | conversion-2026.12.01-1 | rec-2026.12.01-1 | 각각 1 |
| 정상 교체·별칭 불일치 후 동일 실행 재시도 | conversion-2026.12.01-2 | rec-2026.12.01-2 | 각각 2 |
| 직전 준비 완료 묶음으로 복구 | conversion-2026.12.01-1 | rec-2026.12.01-1 | 각각 1 |
| online-v2에서 online-v1으로 복구 차단 | conversion-2026.12.01-3 | rec-2026.12.01-3 | 각각 3 |

실제 Airflow 3.4 스케줄러에서 `qa-duplicate / snapshot-duplicate`는 Soda 검사 10개 중 1개 실패로 두 모델 모두 gate가 실패하고 train이 `upstream_failed`였다. `qa-good / snapshot-good`는 10개 모두 통과했다. 합성 학습·평가 입력으로 구매는 `switched`(3 → 4), 추천은 현재 팀 판정 기준으로 `defer`였다. 이어서 다음 마감의 qa-good-again에서 후보 별칭 수동 삭제 없이 구매 4 → 5 교체에 성공했다. current.json 쓰기 직후 응답을 유실시킨 apply는 두 번째 시도에서 production과 상태 확인을 마쳤다. 구매 게시기 콜백으로 5 → 4 복구와 같은 실행 재시도 후 4 유지도 확인했다. 실제 팀 스냅샷과 쇼핑 API에 대한 통합 확인은 별도다.

### 격리 환경에서 재현

MLO 루트의 새 Compose 프로젝트에서 순서대로 실행한다. 검증은 최초 등록 숫자 버전 1부터 시작한다. 같은 이름의 기존 시험 환경을 보존하려면 `COMPOSE_PROJECT_NAME`을 새 이름으로 지정한다. `rec-mlflow:3.18.0`, 프로젝트 Airflow·Spark 기본 이미지가 필요하다.

```sh
docker compose -f mlops/checks/version_stack.yaml up -d --build registry objects relations api
docker compose -f mlops/checks/version_stack.yaml exec -T api python -m mlops.checks.verify_model_versions
docker compose -f mlops/checks/version_stack.yaml run --build --rm quality-check
docker compose -f mlops/checks/version_stack.yaml up -d --build airflow-check
docker compose -f mlops/checks/version_stack.yaml exec -T airflow-check airflow dags list
# common_model_retraining 등록을 확인한 뒤 실행한다.
docker compose -f mlops/checks/version_stack.yaml exec -T airflow-check python -m mlops.checks.check_airflow
```

### 2026-12-02 추천 워커의 감사·게시 정책 검증 (#154)

로컬 `common_model_retraining`에서 #149 병합본(`3b7ac80`)의 `ml.retraining.recommendation_worker:create_worker`와 `ml.retraining.recommendation_inputs:create_inputs`를 실행했다. 합성 행동·요청 파일을 내보낸 Delta 버전을 Soda로 검사하고, #141의 게시기(`f80d880`)로 같은 실행의 감사 행을 S3에 저장했다.

| 확인 항목 | 실행 결과 |
|---|---|
| 실행 ID / 스냅샷 / 감사 시도 | `local-rec149-lh8e78t2` / `snapshot-local-rec149-lh8e78t2` / `1` |
| 감사와 학습 입력 | 품질 검사 10건 모두 통과. DAG가 읽은 감사 행, 학습 요청, 입력 명세의 `delta_versions`는 모두 `{"silver_behavior": 0}` |
| 입력 명세 SHA-256 | `d774c4f683224228cf97c785aefa48c82a956c88c8ddc258a634418c2cc2a1c6` (워커에 지정한 해시와 일치) |
| 추천 정책 | 입력 명세의 `publication.policy`와 워커가 저장한 `publication.json`의 정책 전체가 일치. `recommendation_limit`은 JSON 정수 `10` |
| 추천 태스크 | `gate`, `prepare`, `relations`, `train`, `compare`, `register`, `apply` 모두 `success`. 최종 반환값은 `defer` |

추천 워커는 관계표를 적재하고 LightGBM 학습·비교를 마쳤다. 구매 정답이 있는 평가 요청은 4건으로 최소 기준 100건에 미달해 게시를 보류했다. 이 실행에서 새로 등록된 추천 모델은 0개이며 배포용 `policy.json`도 생성되지 않았다.

공통 DAG 전체 상태는 `failed`였다. 로컬 환경에 203번 구매 워커를 설정하지 않아 `conversion_model.prepare`가 실패했다. 팀 공식 모델의 게시와 쇼핑 API 로딩은 177번·202번 준비 후 검수할 항목이다.

## 252번 성능 하락 요청과 282번 입력 확인

정기 요청은 계속 `replay_automation`에 들어간다. 성능 하락 요청은 ML의 `prepare_decline_request`가 반환한 `request`가 있을 때만 인증된 Airflow 클라이언트로 `performance_decline_retraining`에 제출한다. 진입 DAG는 일정 없이 일시 정지 상태로 등록한다. 배포 승인 후에만 활성화한다. ML 제출기에서는 DAG 실행 ID를 요청의 `run_id`와 동일하게 지정하고, 반환된 요청 전체를 `conf`로 전달한다. 성능 판정 결과나 명세를 정기 요청으로 변환하지 않는다.

진입 작업은 `T-DRIFT-01` 성능 판정과 공통 품질 검사를 다시 실행한다. 분포 변화만 있거나 한 구간만 하락하면 공통 DAG를 호출하지 않는다. 검증을 통과하면 같은 `run_id`로 `common_model_retraining`에 전달한다. 기존 실행을 초기화하지 않는다. ML 이미지 교체 중에는 전달 작업이 대기한다. Airflow 밖에서 성능 보고서를 생산하고 제출하는 작업은 ML이 담당한다.

공통 품질 작업은 학습 실행 ID를 재생 ID와 구분하고 `quality/<run_id>/<snapshot_id>/<audit_attempt>.json`의 실제 감사 결과를 읽는다. 두 입력 명세의 SHA-256, 전체 `delta_versions`, 감사 시도, 두 검사 통과 기록, 감사 내용 및 현재 공용 정책의 해시를 대조한 뒤에만 모델 준비 단계로 넘어간다. 기존 감사와 이미 확보한 학습 마감 기록은 보존한다.

검수 시 00시·06시 UTC의 실행 ID, 스냅샷, Delta 버전, 두 명세 SHA-256과 감사 시도를 남긴다. 추천만 틀린 경우와 구매만 틀린 경우에는 두 학습 작업이 시작되지 않았음을 확인한다. 1시간 자료는 별도 요청으로 기간 부족 또는 판정 건수 부족 사유를 확인한다.

## 279번 독립 시험 준비

[#366](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/pull/366)이 병합되고 새 시험 이미지가 검증된 뒤 별도 작업 파드에서 진행한다. 실행 ID `ml279-trial-*`와 같은 값을 `ML_FEATURE_TRIAL_RUN_ID`에 지정한다. 별도 출력·마감 기록·관계표 DB, 읽기 전용 기준 포인터, 시험 전용 모델 등록명 `rec_recommendation_test_279`와 `rec_conversion_test_279`를 사용한다. 두 시험 등록명에 `production` 별칭을 두지 않는다. 시험 작업 파드의 등록·게시 단계에서도 운영 포인터·별칭·DB 쓰기를 차단한다. `feature_definition_mismatch` 보류와 교체 미호출을 실행 ID 및 API 전후 버전·해시와 함께 기록한다.
