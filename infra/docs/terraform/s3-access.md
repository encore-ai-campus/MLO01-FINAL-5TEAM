# #430 1단계 · RustFS에서 S3로 옮길 때의 데이터와 권한

[실행 가이드](README.md) · [구성과 비용](design.md) · [Cloud 렌더러](../../srcs/terraform/scripts/render.py) · [기존 정책](../../srcs/support/rustfs/)

**범위**  #430 워크트리에서 Cloud 렌더 대상, 관련 실행 코드, 온프레미스 정책 5개와 생성기 1개를 대조했다. 아래 경로는 코드에서 확인한 키 규칙이다. 실제 버킷 목록, Secret, 배포 이미지 내부, 작업별 호출 내역은 조회하지 않았다. 권한표와 ServiceAccount 이름은 2단계 설계 입력이며 아직 적용하지 않았다. Hybrid의 RustFS·MLflow와 온프레미스 정책은 유지한다.

> 2단계 갱신. 아래는 1단계 조사 당시 기록이다. 워커 공통 S3 프로필은 제거했으며 현재 구현한 권한과 연동 규격은 [identity](identity.md)에 있다.

## 무엇을 누가 만드는가

| 담당 | 생성·관리 대상 | 반복 실행 기준 |
|---|---|---|
| #430 Terraform | 로컬 상태 관리와 Cloud 데이터 버킷, 버전 관리·암호화·공개 차단·TLS, IAM 신뢰·권한, CloudFront OAC | storage가 자신이 관리하는 데이터 버킷 정책을 단독 소유한다. 기존 외부 버킷은 소유자와 정책을 확인하고 자동 인수하지 않는다. |
| #432 Ansible 및 관리자용 배포 작업 | 클러스터·ServiceAccount 설정, 공개키 추출, 전용 게시 주체를 통한 OIDC 파일 게시와 확인 | 서명 개인키는 Control Plane에 둔다. 새 도메인 또는 공개키 변경 시 공개 문서만 갱신한다. |
| 초기 이관 작업 | 승인한 기준 모델과 필요한 입력만 전용 임시 권한으로 복사하고 검증 | Ansible은 실행을 조율할 수 있다. 검증 도구가 대상 버킷과 기존 버전을 확인하고 같은 내용은 건너뛴다. 충돌 시 중단한다. |
| 서비스·배치 | Delta, 체크포인트, 모델 등록과 승격, MLflow Artifact, 마감 결과 | 업무 코드의 조건부 쓰기, 검증과 재시작 절차를 그대로 사용한다. |

[Amazon S3 키 구조](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-keys.html)에 따라 빈 폴더를 미리 만들지 않는다. 예를 들어 Delta 로더가 첫 객체를 쓰면 해당 접두사가 보인다. IAM은 객체가 생기기 전에도 그 경로를 지정할 수 있다.

모든 업무 키는 `team5-shop-cloud` 기준 상대 경로다. Terraform 상태는 관리 PC의 `states/`에만 둔다. `{run}`은 해당 작업에 승인된 실행 ID이고 `{trial}`은 검증된 후보 ID다. 서로 같다고 가정하지 않는다. `{model}`은 rec_model 또는 conversion_model이다. 아래 중괄호는 실제 값으로 치환할 자리이며 IAM 와일드카드가 아니다.

## 스트리밍과 복구

[Delta 설정](../../srcs/kubernetes/delta/storage.yaml) · [테이블 계산](../../../data-pipeline/data06/delta_paths.py) · [체크포인트 계산](../../../data-pipeline/data06/checkpoint_paths.py) · [Spark 처리](../../../data-pipeline/data06/refined.py)

| 실행 주체와 근거 | 읽는 데이터 | 쓰는 데이터와 제약 |
|---|---|---|
| [재생기](../../../data-pipeline/reco/replay_parquet.py) | 기존 실행 입력 | Kafka로 직접 전송. 재생만으로 S3 IAM 권한을 부여하지 않는다. 입력을 S3로 옮길 경우 별도 검토한다. |
| [Delta Loader](../../srcs/kubernetes/spark-operator/streaming/delta.yaml) | Kafka 및 해당 실행의 기존 테이블, Delta 로그와 체크포인트 | `bronze/shop_events/{run}/{table}/`, `silver/shop_events/{run}/{table}/`, `gold/session_features/{run}/gold_session_feature/`, `checkpoints/data08-crossvm/layered-delta-v1/split/{run}/delta-checkpoint/` |
| [Spark Decision](../../srcs/kubernetes/spark-operator/streaming/decision.yaml) | Kafka, 자기 체크포인트 | Spark 상태 저장 시 `checkpoints/data08-crossvm/split/{run}/decision-spark-checkpoint/`. SQLite 경로와 구분한다. |
| [Live Spark Decision](../../srcs/kubernetes/live-spark-decision/decision.yaml) | 실시간 입력 및 자기 체크포인트 | Spark 상태 저장 시 `checkpoints/data08-crossvm/live-inline-v2/split/{run}/decision-spark-checkpoint/`. 다른 실행 전체에 권한을 열지 않는다. |
| [피드백 수집](../../srcs/kubernetes/feedback/deployment.yaml) | Kafka, 자기 Delta와 체크포인트 | [테이블 계산](../../../data-pipeline/data06/feedback_storage.py)과 [작업 코드](../../../data-pipeline/data06/feedback.py) 기준 `silver/shop_events/feedback-bronze-1216/bronze_feedback/`, `checkpoints/data08-crossvm/feedback-6ac79500/feedback/feedback-bronze-1216/checkpoint/`. 이전 형식 레코드가 들어오면 같은 실행의 logs/ 테이블도 읽고 쓴다. 테이블 이름과 저장 계층이 다르다. |
| [Redis DB0 복구](../../srcs/kubernetes/redis-consumer/recover-lost-db0.py) | 승인된 Delta 버전과 [복구 manifest가 가리키는 입력](../../../data-pipeline/data06/recover_redis.py) | Redis 복구가 목적이다. probe와 rebuild Job을 구분한다. 실제 재개 단계가 쓰는 경우에만 해당 `split/{run}/redis-recovery-{generation}/`을 허용한다. |

- Bronze 테이블 후보는 raw, bronze_behavior, bronze_behavior_live다. Silver 후보는 refined, rejected, silver_behavior, silver_behavior_live다. [Gold 호환 코드](../../../data-pipeline/data06/session_feature_tables.py)의 feature_history는 이전 형식이다. 실행 방식에 맞는 테이블만 선택한다.
- Spark에는 각 테이블 아래의 `_delta_log/`, 데이터 파일, 필요한 임시 파일까지 포함한다. 객체 읽기·쓰기와 제한된 목록 조회를 기본 후보로 두고 삭제, 멀티파트 중단·파트 조회는 실제 커밋·정리 경로에서 검증한다. `DeleteObjectVersion`은 기본 제외한다.
- 체크포인트 위치를 기록하는 로컬 파일과 `/state`의 처리 완료 기록도 사용한다. S3에 체크포인트가 있다는 사실만으로 EC2 삭제 후 복구가 보장되지 않는다. 복구 시험 전 원래 실행 ID, 토픽 오프셋, 승인 버전, 공유 볼륨 자료를 같이 확인한다.

## 일 마감과 학습 품질

| 작업 | 실제 경로와 동작 |
|---|---|
| [마감 Job](../../srcs/kubernetes/day-close/run.py) 및 [경계 처리](../../srcs/kubernetes/day-close/boundary_runner.py) | `silver/shop_events/{run}/silver_behavior/`의 지정 버전 읽기. 자동 경계 확인 시 지정한 Bronze 입력과 10월 기준 Parquet 위치를 별도로 확인한다. Parquet가 /state에 있으면 S3 권한이 필요 없다. |
| [단독 인기 목록 게시](../../../data-pipeline/data09/publish_fallback_popularity.py) | `fallback/{run}/manifest.json`과 `fallback/{run}/{version}/popular.json`, `popular.json.sha256`을 읽고 조건부로 쓴다. |
| [경계별 게시](../../../data-pipeline/data09/boundary_publish.py) | `day-close/{run}/{day}/r{revision}/interest/{uuid}/`에 Parquet를 쓴다. 독립 게시 시 같은 revision의 quality-{sha}.json, fallback-{sha}.json과 `day-close/{run}/manifest.json`을 사용한다. |
| [온라인 게시](../../../data-pipeline/data09/online_commit.py) | 위 interest 결과와 quality-{sha}.json, fallback의 popular.json 및 체크섬을 사용한다. 온라인 manifest는 Redis `rec:day-close:{run}:manifest`다. [Airflow 마감 검증](../../../mlops/replay_daily.py)은 기록된 quality 객체를 읽는다. |
| [품질 게시](../../../mlops/quality_publication.py) 및 [학습 품질 확인](../../../ml/retraining/quality_inputs.py) | 생산자는 `quality/{run}/{snapshot}/{attempt}.json`을 게시하고 지정된 Delta 루트의 감사 테이블에도 기록한다. 학습 검증은 JSON 읽기만 허용한다. 공식 파일 입력 모드는 파일 검증을 따른다. day-close의 품질 파일과 구분한다. |

같은 Job 안에서 여러 단계가 실행되면 하나의 ServiceAccount 권한을 공유한다. 마감의 읽기와 게시를 엄격히 분리하려면 Job 경계도 분리해야 한다.

## 모델과 Artifact

| 실행 주체 | 읽기 | 쓰기 및 분리 기준 |
|---|---|---|
| [MLflow 서버](../../srcs/kubernetes/mlflow/components.yaml) | `rec/` 아래의 해당 실험 Artifact | `--serve-artifacts`와 `s3://team5-shop-cloud/rec/` 사용. 서버가 Artifact를 쓴다. 클라이언트의 기존 실험 URI가 직접 S3를 가리키는지는 실배포 전에 확인한다. 삭제·정리 권한은 보류한다. |
| [재학습 태스크](../../../ml/retraining/airflow_tasks.py) | 승인된 품질 입력, 현재 모델, 필요한 기준 버전 | `models/retraining/{model}/training-cutoffs/`의 실행별 잠금·선택 기록. 공식 입력과 공유 볼륨 경로를 임의로 S3로 옮기지 않는다. |
| [추천 등록](../../../ml/retraining/recommendation_worker.py)·[전환 등록](../../../ml/retraining/conversion_worker.py) | 자기 후보를 검증하여 다시 읽는다. | [등록 코드](../../../ml/trial_registry.py) 기준 `trials/{trial}/{model}/bundles/{version}/`의 파일, registration 기록, 모델별 current.json과 candidate-verified.json. 승인된 후보 범위에서만 읽기·조건부 쓰기. 운영 포인터 변경 권한은 제외한다. |
| [승격·롤백](../../../mlops/model_versions.py) | 후보 포인터와 검증 마커, 해당 번들, 기존 운영 포인터와 이력 | `models/retraining/{model}/current.json`, `history/{digest}.json`, `operations/{run}/{action}/`의 작업 기록. [DAG](../../../mlops/retraining_dag.py)가 호출한다. 일반 서빙 Pod에 쓰기 권한을 주지 않는다. |
| [추천 로더](../../../web/recommendation_api/serving_runtime.py) | REC_CURRENT_KEY → [포인터의 bundle_key](../../../web/recommendation_api/request_bundle.py) → manifest.json, ranker.txt, feature_schema.json, policy.json. 체크섬에 선택 파일이 있으면 serving-selection.json과 ranking-comparison.json도 함께 읽는다. | 읽기 전용. price-model.json은 [등록 검증](../../../ml/trial_registry.py)에 쓰인다. 일반 추천 로더의 필수 세 파일과 구분한다. |
| [전환 로더](../../../web/recommendation_api/conversion_model.py) | `models/retraining/conversion_model/current.json`과 승인된 `trials/{trial}/conversion_model/bundles/{version}/purchase.json` | 읽기 전용. |
| [인기 목록 서빙](../../../web/recommendation_api/fallback_popularity.py) | 승인된 run과 version의 popular.json 및 체크섬. 독립 게시 모드는 manifest.json도 필요하다. | 읽기 전용. Redis가 manifest를 공급하는 온라인 모드와 구분한다. |
| [버전 확인 API](../../../mlops/version_api.py) | 운영 포인터와 read_trial이 검증하는 번들 | Cloud 렌더 대상에 별도 Deployment가 확인되지 않았다. 실행 위치 확인 후에만 부여한다. |

[Backend Deployment](../../srcs/kubernetes/backend/deployment.yaml)의 FastAPI 컨테이너 하나에 추천과 전환 설정이 함께 있다. 현재 구조에서는 두 종류의 읽기 범위를 한 ServiceAccount에 묶는다. [서빙 가이드](../kubernetes/serving.md)의 REC_CURRENT_KEY 및 REC_RELATION_DSN은 Secret 참조와 별도로 값 공급을 확인한다. 현재 Cloud 렌더러가 REC_BUNDLE_BUCKET만 넣는 것으로는 세 값이 모두 준비됐다고 판단할 수 없다.

## 기존 RustFS 정책과의 차이

| 원본 | 기존 허용 | Cloud 변환 시 확인할 점 |
|---|---|---|
| [delta-layer-access](../../srcs/support/rustfs/delta-layer-access.json) | bronze/shop_events와 gold/session_features에서 제한된 ListBucket, GetObject, PutObject, DeleteObject, AbortMultipartUpload, ListMultipartUploadParts | Silver와 체크포인트가 빠졌다. 기존 삭제 범위를 전 서비스로 복제하지 않는다. 역할별 작업 경로에서만 커밋·재시작·정리를 시험한다. |
| [airflow-retraining](../../srcs/support/rustfs/airflow-retraining-policy.json) | 두 모델 운영 경로의 읽기·쓰기, quality 읽기, 지정 접두사 목록 조회, 특정 과거 추천 후보 7개 객체 읽기 | 새 trials 등록 쓰기와 day-close 품질 읽기가 없다. 과거 후보 하나를 하드코딩하지 않고 등록·검증·승격을 분리한다. |
| [rec-model-serving](../../srcs/support/rustfs/rec-model-serving-policy.json) | 추천 운영 경로, 후보 네 종류 파일, 일부 인기 목록 조회. ListBucket은 운영 current.json 접두사로 제한 | 두 선택 파일이 있는 번들은 현재 후보 허용 목록만으로 부족하다. 승인된 버전의 실제 파일 목록을 적용한다. |
| [team5-conversion-model-read](../../srcs/support/rustfs/team5-conversion-model-read.json) | 전환 current.json과 후보 purchase.json 읽기 | 기존 경로의 trial·버전 범위를 승인본으로 제한한다. |
| [fallback-publisher](../../srcs/support/rustfs/fallback-publisher-policy.json) | rehearsal-20261210 한 실행의 목록·읽기·쓰기 | [런타임 설정](../../srcs/kubernetes/backend/kustomization.yaml)의 nov-full-20261212와 다르다. 실제 승인한 run을 게시자와 독자 양쪽에 전달한다. |
| [fallback_read_policy.py](../../srcs/support/rustfs/fallback_read_policy.py) | 승인 run의 manifest와 지정 버전별 인기 목록·체크섬을 조립 | 생성 규칙을 재사용한다. RustFS ARN과 과거 리허설 허용 목록은 그대로 복사하지 않는다. |

## ServiceAccount 분리 제안

아래는 권한 경계다. 실제 IAM Role 수는 배포되는 작업과 같은 Pod 안의 컨테이너 구성을 확인한 뒤 확정한다.

| 현재 구성 | 2단계 후보 | 검증 사항 |
|---|---|---|
| [Delta](../../srcs/kubernetes/spark-operator/streaming/delta.yaml)와 [Decision](../../srcs/kubernetes/spark-operator/streaming/decision.yaml)이 team5-spark-driver 공유 | delta-loader, spark-decision | 각 Driver와 Executor에 같은 작업 범위의 별도 토큰을 전달한다. Executor에 파드 생성 권한을 상속시키지 않는다. |
| Live decision-driver, 피드백 별도 SA 미지정 | live-decision, feedback-loader | 두 체크포인트 사이의 교차 접근을 거부한다. |
| [airflow-scheduler와 Task 템플릿](../../srcs/kubernetes/airflow/executor.yaml) | scheduler는 기본 S3 없음, daily-check, training-register, model-promote | [DAG](../../srcs/kubernetes/airflow/dags/common_model_retraining.py)의 instance-profile 분기와 Task override를 점검한다. 파드 생성 권한으로 다른 SA를 지정할 수 없도록 Namespace 또는 Admission 정책 검토. |
| [마감 Job](../../srcs/kubernetes/day-close/job.yaml), [Redis 복구](../../srcs/kubernetes/redis-consumer/recovery-db0-cronjob.yaml) | day-close, redis-rebuild | 템플릿에서 최종 생성된 Job까지 확인한다. redis-db0-probe 자체에는 S3 권한을 기본 부여하지 않는다. |
| backend, mlflow의 전용 SA 미지정 | backend-read, mlflow-artifact | 업무별 읽기와 쓰기 분리. backend-env 등 기존 Secret이 정적 AWS 인증을 주입하지 않는지 키 이름만 점검한다. |
| Frontend, 진입 Envoy, 재생기, 일반 Kafka·DB | S3 Role 기본 없음 | 새 접근 근거가 생길 때만 추가한다. |
| 향후 EBS CSI Controller, OIDC 게시 작업 | ebs-csi-controller, 별도 관리 주체 | CSI에는 업무 버킷 권한이 없다. OIDC 게시자는 초기 STS 연동 없이도 동작하는 관리 주체를 쓴다. |

## 이관 및 검증 순서

1. **초기 입력 확정**  승인된 운영 포인터가 가리키는 정확한 번들, 필요한 fallback 버전과 체크섬, 실제 실행할 작업의 원천 Parquet·품질 자료만 목록화한다. PostgreSQL 관계 데이터, Redis manifest, MLflow 메타데이터, 공유 볼륨의 의존성도 확인한다. 저장소 전체 동기화는 하지 않는다.
2. **게시**  새 대상에 불변 파일부터 전송하고 원본과 체크섬을 대조한다. 이미 있는 다른 내용은 덮어쓰지 않는다. 모델 변경은 검증 후 기존 승격 절차로 운영 포인터를 갱신한다. 시험 재시작 때마다 초기 모델로 되돌리지 않는다.
3. **인증 전환**  공통 워커 프로필을 제거했다. [서비스별 IAM](identity.md)은 업무 역할의 oidc/ 접근을 거부한다. 관리 주체만 `oidc/.well-known/openid-configuration`과 `oidc/keys.json`을 게시하게 한다. CloudFront 읽기는 해당 배포 ARN과 두 객체로 제한한다.
4. **회귀 검증**  Cloud 렌더러에서 S3A, Airflow Task, Backend에 Web Identity를 설정한다. [Spark 이미지 정의](../../srcs/support/compatibility/Dockerfile)에서 Hadoop AWS 3.5.0과 SDK v2 번들 2.35.4를 확인했다. 실제 Driver·Executor 이미지, 토큰 갱신, 허용한 SA와 다른 SA의 권한 구분은 별도 검증한다.
5. **거부 검증**  모든 업무 역할에서 oidc/ 변경, 다른 실행의 쓰기와 삭제를 거부한다. 서빙 역할은 운영 포인터 변경도 거부한다. 승인본의 이전·신규 버전을 먼저 함께 읽게 한 후 전환하고 롤백 기간 뒤 이전 권한을 회수한다.
6. **시험 종료**  실행 ID와 재개에 필요한 데이터를 확인하고 시험 리소스만 정리한다. 데이터 버킷과 버전은 유지한다. 기존 권한표만으로 DeleteObject, DeleteObjectVersion 또는 버킷 전체 목록 조회를 추가하지 않는다.
