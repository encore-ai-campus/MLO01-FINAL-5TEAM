# Airflow 공통 템플릿 파드

추천·구매 전환 모델이 공통 DAG에 모델 이름과 재생 데이터 마감 시각을 전달하는지 확인한다. DAG와 단일 파드 배포 설정은 [template.yaml](template.yaml)에 있다. 검증용 실행 이력과 로그는 컨테이너를 교체하면 초기화된다.

대상 Kubernetes 노드에서 `final-project/airflow:3.4.0-ubuntu24.04` 이미지를 사용할 수 있어야 한다. 해당 클러스터의 kubectl 컨텍스트를 선택한 뒤 MLO 저장소 루트에서 실행한다.

```sh
kubectl apply -f mlops/deploy/airflow/template.yaml
kubectl rollout status deployment/airflow-template
kubectl port-forward deployment/airflow-template 8080:8080
```

[로컬 Airflow 화면](http://127.0.0.1:8080)에서 `common_model_template`을 수동 실행한다. `model`에는 `recommendation` 또는 `purchase_conversion`을, `cutoff_utc`에는 시간대가 포함된 마감 시각(예: `2019-11-08T00:00:00Z`)을 넣는다. `record_training_window` 태스크가 성공하면 XCom에서 모델 이름과 UTC로 정규화된 마감 시각을 확인할 수 있다.

## 188번 공통 DAG와 게시기 인계

김영주 담당 ML 단계는 `common_model_retraining` 안에서 추천과 구매 각각 `add_model_tasks(model, request, audit, targets, worker)`로 연결된다. 두 모델이 같은 실행 번호·스냅샷·마감 시각을 받는다. DAG는 한 번에 실행 하나와 태스크 하나를 허용한다. 재생기가 고정한 실행 번호를 Airflow `--run-id`와 요청의 `run_id` 양쪽에 전달한다. 팀 설정은 기본 168시간, 시연 6시간이며 둘 다 재생 시각 기준이다. 재생 시계 트리거는 호출 측에서 제공한다. [공통 DAG](../../retraining_dag.py) · [ML 단계와 판정 기준](../../../ml/retraining/README.md)

1. **이미지와 작업자.** MLO 루트에서 `docker build -t mlo-188-airflow:3.4.0 -f mlops/deploy/airflow/Dockerfile .`로 빌드하고 클러스터 노드에 이미지를 배포한다. 매니페스트의 Airflow 이미지를 이 이미지 또는 팀 ML 워커를 포함한 파생 이미지로 지정한다. 파드 환경의 `MLO_TRAINING_WORKER`에는 인자 없이 작업자 객체를 반환하는 팀 팩토리를 `패키지.모듈:함수`로 지정한다. 팩토리는 DAG 파싱 시 호출되므로 DB 접속이나 학습은 태스크에서 수행한다.
2. **데이터 감사.** 데이터 워커는 검사한 스냅샷의 `run_id`, `snapshot_id`, 시도 번호와 실제 `quality_gate.evaluate()` 결과를 `publish_audit(...)`에 전달한다. 이 함수가 실행별 Delta 감사 행을 저장하고 다시 읽어 RustFS에 게시한다. 기존 감사 행에 식별자가 없다면 원본 스냅샷과의 연결 근거가 필요하다. 학습 요청은 같은 `audit_attempt`를 지정한다. 데이터 워커의 Python 경로에는 MLO 루트와 `data-pipeline/data09`를 포함한다. [감사 행 저장·조회](../../quality_publication.py)
3. **ML 작업자.** PR #139의 학습·평가·후보 등록·서빙 사전검증 메서드와 `live_feature_version(context)`를 제공한다. 이 메서드는 현재 실시간 데이터 생산자가 사용하는 피처 정의 버전을 반환한다. `register_candidate`는 기존 등록 절차로 `trials/<run_id>/<모델>/current.json`과 `candidate-verified.json`을 만든다. 공통 게시기가 교체, 실제 HTTP 상태 확인, 복구를 담당한다.
4. **서비스 연결.** 게시기에는 `MODEL_BUCKET`, `MODEL_PREFIX`, `MLFLOW_TRACKING_URI`, S3 접속 환경과 공유 잠금 및 추천 관계 확인용 `REC_POSTGRES_DSN`을 지정한다. 등록 모델마다 권위 있는 현재 파일은 한 경로로 고정한다. `MODEL_VERSION_API`는 모델 로딩 HTTP 서비스의 기본 주소다. 제공된 `mlops.version_api:app`의 내부 경로는 `/internal/model-version/{rec_model|conversion_model}`이다. S3 파일을 읽고 체크섬 및 추천 관계표 준비 상태를 확인한 뒤 모델을 로딩하고 고정 입력을 예측한다. 팀 쇼핑 엔드포인트와 비교하려면 그 서비스가 실제 사용한 배포 버전과 묶음 SHA-256을 받아 대조한다. 교체 뒤 확인의 API 재조회는 실제 API가 새 묶음을 읽을 시간을 기다리며 `MODEL_VERSION_WAIT_SECONDS`(기본 30초)·`MODEL_VERSION_POLL_SECONDS`(기본 1초)로 한도를 정한다. 기다리는 동안 현재 버전 파일·MLflow production이 다른 버전으로 바뀌면 바로 실패하며, 새 버전·묶음 체크섬·MLflow 버전이 모두 일치해야 통과한다. API가 이전 버전 또는 일시적인 503을 반환하면 한도 안에서 다시 확인하고, 인증 오류·잘못된 묶음은 성공으로 처리하지 않는다. 이 값은 API 재조회 대기 한도이며 객체 저장소·MLflow 조회는 각 클라이언트의 연결·읽기 시간 제한을 따른다.

되돌리기 뒤에도 같은 대기 한도로 API를 다시 조회한다. API의 이전 모델 버전·묶음 SHA-256이 현재 버전 파일 및 MLflow `production`의 버전·체크섬과 모두 일치해야 `rolled_back`으로 끝난다. API가 아직 실패한 새 모델을 읽고 있거나 일시적으로 503을 반환하면 한도 안에서 다시 확인한다. 한도 초과·체크섬 불일치·MLflow 불일치는 예외로 남겨 태스크를 실패시킨다. 기존 태스크 재시도는 같은 실행의 되돌리기 기록을 재사용하며 실패한 새 모델을 다시 게시하지 않는다.

요청 공통 필드는 `run_id, snapshot_id, audit_attempt, mode, sample_version, delta_versions, cutoff_utc`다. 직전 마감은 `previous_cutoff_utc`에 넣는다. `models.rec_model`에 현재 배포 버전과 학습 코드의 전체 커밋, `models.conversion_model`에 현재 배포 버전과 평가 구간을 넣는다. 승인된 요청 JSON을 사용해 `airflow dags trigger common_model_retraining --run-id "$RUN_ID" --conf "$(cat request.json)"`으로 실행한다.

### 버전 교체와 복구

아래 명령은 모델 등록이 완료된 작업자 환경에서 실행한다. `--expected-current`는 API가 읽어야 할 기존 배포 버전이며, 첫 배포에는 `empty`를 쓴다. `--live-feature`는 현재 실시간 피처 정의다. [공통 게시기](../../model_versions.py)

```sh
python -m mlops.model_versions promote --model rec_model --run-id "$RUN_ID" --trial-id "$TRIAL_ID" --expected-current "$OLD_VERSION" --live-feature "$FEATURE_VERSION"
python -m mlops.model_versions rollback --model rec_model --run-id "$RUN_ID" --expected-current "$NEW_VERSION" --live-feature "$FEATURE_VERSION"
python -m mlops.model_versions reconcile --model rec_model --run-id "$REPAIR_ID" --expected-current "$ACTIVE_VERSION"
```

게시기는 직전 파일을 보존하고 원본 ETag 조건으로 현재 파일을 쓴다. 쓰기에 성공한 파일을 다시 읽은 후 MLflow `production` 별칭을 맞춘다. 별칭 호출 실패나 응답 유실 때에는 같은 인자로 재시도하거나 `reconcile`로 현재 파일에 맞춘다. 두 저장소를 갱신하는 사이에는 일시적으로 다른 버전을 볼 수 있다. apply는 10초 간격으로 최대 두 번 재시도한다. 후보 등록·교체·복구 작업자는 모두 같은 PostgreSQL DB의 세션 잠금을 사용한다. 작업자 연결이 끊기면 PostgreSQL이 잠금을 해제한다. 전환 시 기존 S3 잠금을 쓰는 작업자를 모두 종료한 뒤 새 버전을 함께 배포한다. 실행 종료 시 해당 실행의 후보만 해제한다.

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
