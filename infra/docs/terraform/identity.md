# #430 → #432 · Cloud 서비스 IAM 연동

[접근 경로 조사](s3-access.md) · [IAM 모듈](../../srcs/terraform/environments/identity/main.tf) · [허용 경로](../../srcs/terraform/environments/identity/grants.tf) · [정책 조립](../../srcs/terraform/environments/identity/policies.tf) · [입력 검증](../../srcs/terraform/environments/identity/inputs.tf) · [테스트](../../srcs/terraform/environments/identity/tests/identity.tftest.hcl)

## #432 전달용 · Cloud 모니터링과 S3 인증

~~~text
#430 코드 반영 완료. 실제 AWS 적용 및 클러스터 검증은 대기 중입니다.
1. 워커 SG에서 사설 EC2 11대의 TCP 9100만 수집용으로 허용했습니다.
   #432에서 node_exporter를 각 사설 IP에 바인딩하고 워커의 Prometheus에서 11개 타깃 UP을 확인해 주세요.
2. Kubernetes 설치 시 전용 oidc.value.issuer, jwks_uri를 사용합니다.
   현재 클러스터의 공개 JWKS와 Discovery를 게시하고 kid 일치 확인 후 #430에 알려 주세요.
   개인키와 JWT는 공유하지 않습니다. 클러스터 재생성 때도 공개키를 갱신합니다.
3. 사용할 서비스, run/trial, 서빙 모델과 fallback 버전을 전달해 주세요.
   #430이 OIDC 확인 후 IAM을 적용하고 해당 범위의 최신 generated/cloud-* 파일을 전달합니다.
4. #432에서 service-accounts.yaml, Driver용 RBAC, 워크로드를 순서대로 반영해 주세요.
   CSI 패치는 기존 ebs-csi-controller에 병합합니다. 폴더 전체를 일괄 적용하지 마세요.
   Cloud에는 정적 AWS 키와 RustFS 설정을 넣지 않습니다. pgBackRest는 기존 전용 EC2 프로필을 사용합니다.
5. 실제 Pod별 STS 호출자와 S3 허용·거부, Spark Executor와 Airflow Task, CSI PVC를 검증해 주세요.
~~~

## #432 전달용 · Airflow 추천 관계 적재

~~~text
#430 Cloud 렌더러에 rec_model.relations 전용 DB Secret 참조를 추가했습니다.
#432에서 Airflow 배포 전에 default 네임스페이스에 airflow-model-db Secret을 생성해 주세요.
- 필수 키는 REC_POSTGRES_DSN 한 개입니다.
- team5_shop DB의 rec_writer 계정과 Cloud HAProxy 쓰기 주소를 사용합니다.
  포트는 haproxy_rw_port 설정을 따릅니다. 기본값은 5000입니다.
- 기존 PostgreSQL 앱 계정의 Vault 비밀번호로 구성하고 DSN과 비밀번호를 로그에 출력하지 마세요.
- AWS 키는 넣지 않습니다. 기존 VM의 airflow-model-access도 복사하지 않습니다.
- GitOps에는 최신 Cloud airflow.yaml의 airflow-dag 설정을 반영해 주세요.
  실제 rec_model.relations Pod에서 참조 이름·키와 관계 적재 성공을 확인해 주세요.
~~~

[Cloud DAG 변환 코드](../../srcs/terraform/scripts/airflow_identity.py)는 KubernetesExecutor가 만드는 `rec_model.relations` 작업의 `base` 컨테이너에만 `env[].valueFrom.secretKeyRef`를 설정한다. [PostgreSQL 적재 코드](../../../ml/retraining/retry_policy.py)는 이 DSN으로 연결한다. Secret이나 키가 누락되면 해당 작업의 컨테이너가 시작되지 않는다. 공용 Pod 템플릿, Scheduler, 다른 학습·등록·승격 작업에 이 DSN을 넣지 않는다. 이 작업에 별도 S3 역할도 부여하지 않는다.

#430은 Secret 이름과 키만 생성 파일에 기록한다. 실제 접속 정보는 #432에서 관리한다. [작업별 설정 테스트](../../srcs/terraform/test_airflow_identity.py)와 [생성 파일 검사](../../srcs/terraform/test_rendered_identity.py)는 로컬에서 참조 범위를 확인한다. 실제 클러스터에서 검증할 때도 비밀값을 조회하거나 출력할 필요가 없다.

## 수집 경로

[Cloud 보안 그룹](../../srcs/terraform/environments/cloud/security.tf)은 워커 송신과 대상 수신에 같은 TCP 9100 규칙을 설정한다. 대상은 Control Plane 1대, 워커 4대, PostgreSQL 3대, Kafka 3대다. Redis는 PostgreSQL과 동거한다. 배스천·NLB·인터넷에 수집 권한을 추가하지 않는다. 이 규칙은 워커 SG 단위다. 특정 Prometheus Pod만 허용하는 정책은 아니다.

#432는 최신 Cloud 인벤토리의 사설 IP로 `http://<private_ip>:9100/metrics`를 수집한다. Prometheus가 워커에서 실행되고 실제 수집 트래픽이 워커 SG를 통해 나가는지 확인한다. 별도 Pod 주소로 출발하면 CNI의 라우팅·SNAT부터 확인한다. 주소가 바뀌면 대상 목록도 갱신한다.

## 서비스별 연결표

Role 이름은 `mlo430-cloud-<서비스 키>`다. 배포 시 ARN을 직접 조립하지 않고 출력의 role_arn을 사용한다. 역할에 연결되는 정책은 서비스마다 하나다. 선택하지 않은 서비스는 만들지 않으며 기존 목록에서 제거하면 해당 Role과 정책이 삭제 대상으로 계획된다.

| 서비스 키 | ServiceAccount | 배치 및 허용 범위 |
|---|---|---|
| delta-loader | team5-delta-loader | Delta Driver·Executor. 해당 run의 Bronze·Silver·Gold 및 layered-delta-v1 체크포인트 |
| spark-decision | team5-spark-decision | Decision Driver·Executor. 해당 run의 split 판정 체크포인트만 |
| feedback-loader | team5-feedback-loader | 피드백 작업의 bronze_feedback, logs와 feedback 전용 체크포인트 |
| redis-rebuild | team5-redis-rebuild | 복구 Job만 사용. 해당 run의 세 계층과 마감 결과 조회. probe에는 연결하지 않는다. |
| day-close | team5-day-close | 해당 run의 Bronze·Silver 조회, 마감·인기 목록 게시와 interest Parquet 커밋 |
| quality-read | team5-quality-read | 품질 검증 Task. 해당 run의 quality와 마감 품질 JSON 조회 |
| training-register | team5-training-register | 학습·등록 Task. 품질·기준 모델 조회, 지정 trial과 학습 cutoff 기록 읽기·쓰기 |
| model-promote | team5-model-promote | 승인된 승격·롤백 Task. 후보 읽기, 두 모델의 운영 포인터·이력 및 해당 trial의 작업 기록 쓰기 |
| mlflow-artifact | team5-mlflow-artifact | MLflow 서버. rec/ 아래 조회·저장 및 멀티파트 처리. 삭제 권한 제외 |
| backend-read | team5-backend-read | 한 FastAPI Pod의 추천·전환 읽기. 지정 모델의 포인터, 허용 버전의 번들 파일, 선택한 fallback 버전만 |
| ebs-csi-controller | ebs-csi-controller-sa | kube-system의 CSI Controller만. AWS 관리형 [AmazonEBSCSIDriverPolicyV2](https://docs.aws.amazon.com/aws-managed-policy/latest/reference/AmazonEBSCSIDriverPolicyV2.html) 연결. 태그 조건과 드라이버 호환성 확인. S3 정책 없음 |

[공통 허용 규칙](../../srcs/terraform/environments/identity/policies.tf)은 데이터 버킷 이름과 소유 계정을 제한한다. 업무 정책은 oidc 키·하위 객체 접근을 명시적으로 거부한다. Terraform 상태는 관리 PC에만 둔다. ListBucket은 지정된 접두사에만 허용한다. DeleteObject는 Delta·판정·피드백의 지정 데이터 또는 체크포인트 및 마감 interest 커밋 경로에만 허용한다. 버전 영구 삭제, IAM 변경, 임의 버킷 접근은 부여하지 않는다. AWS 관리형 CSI 정책은 특정 프로젝트 전용 정책이 아니므로 공유 계정의 EBS 태그 범위를 확인한다.

## 실행 전제와 순서

1. 실제 배포 승인 후 [Cloud 준비 절차](oidc.md)에 따라 영구 storage·oidc·OAC를 준비하고 Cloud VM을 만든다. 첫 실행에서 identity가 없으면 `render`는 프론트와 Prometheus 스토리지 정의를 만든다. CLOUD_LIVE_RUN_ID가 있으면 실시간 판정기와 Redis 소비자도 포함한다. 이 단계에서도 #432는 인벤토리로 Kubernetes 설치를 진행할 수 있다.
2. #430이 `bash infra.sh output --mode oidc`의 `oidc.value`를 전달한다. #432는 [공개키 게시 절차](oidc.md)를 따른다. `--service-account-issuer`와 `--service-account-jwks-uri`는 전용 배포를 가리킨다. 현재 서명키의 kid와 공개 JWKS를 대조하고 두 HTTPS 주소를 확인한다. `verify-oidc`만으로 현재 클러스터의 서명이나 STS 교환까지 검증되지는 않는다.
3. #430은 [입력 예시](../../srcs/terraform/.env.example)의 `TF_VAR_identity_services`와 `TF_VAR_identity_scope`에 승인된 실제 값을 지정한다. 예시 ID는 배포용이 아니다. 관리 WSL의 `infra/srcs/terraform`에서 별도 명령에 사용할 환경변수도 내보낸다. 로컬 state, .env, 비밀키는 전달하지 않는다.

~~~bash
set -a
source .env
set +a
bash infra.sh verify-oidc
bash infra.sh setup --identity
bash infra.sh output --mode identity
~~~

4. `setup --identity`는 최초 생성 후 재사용한다. 통합 실행이 소유한 Cloud가 있으면 새 파일도 만든다. 서비스 목록·권한 범위가 바뀌거나 이전 출력 형식을 갱신할 때는 `bash infra.sh plan --mode identity`로 변경 범위를 검토하고 승인 후 `bash infra.sh apply --mode identity`, `bash infra.sh render --mode cloud` 순으로 다시 생성한다. 서비스용 Cloud와 영구 identity는 별도 상태로 관리한다.
5. #430은 `binding.value.scope`, `service_accounts.value`와 이번 생성 경로의 필요한 파일만 전달한다. [검사 코드](../../srcs/terraform/scripts/identity_bridge.py)는 선택한 서비스, 범위, 계정, 버킷, 전용 issuer·OAC 및 IAM 역할이 로컬 출력과 맞는지 확인한다. AWS에 실제로 적용된 권한이나 현재 클러스터의 키까지 보증하지 않는다.
6. 시험 종료 때 #432는 PVC 등 AWS 작업을 마친 다음 이전 키를 회수한다. identity와 전용 CloudFront, OAC는 유지한다. 다음 시험에 기존 역할이 있어도 새 클러스터의 JWKS 게시와 검증이 끝나기 전에는 S3 작업을 시작하지 않는다.

## #432 적용 파일과 확인 사항

[Cloud 렌더러](../../srcs/terraform/scripts/render.py)가 매번 새 `generated/cloud-*/`에 파일을 쓴다. 출력된 이번 경로를 사용한다. 이전 파일을 섞지 않는다. Ansible과 클러스터 적용은 자동 실행하지 않는다.

| 산출물 | #432 적용 방법 |
|---|---|
| `service-accounts.yaml` | 선택된 업무 SA만 먼저 적용한다. 전부 선택하면 default에 업무 SA 10개와 Spark Executor 전용 2개가 생성된다. CSI SA는 차트가 소유한다. |
| `patches/ebs-csi-controller.patch.yaml` | CSI 설치 시 kube-system의 ebs-csi-controller Deployment에 strategic merge로 병합한다. 컨테이너 ebs-plugin과 SA ebs-csi-controller-sa 이름을 확인한다. 독립 Deployment로 생성하지 않는다. 리전·VPC 설정과 워커별 CSINode 등록 후 Prometheus 소비 Pod 배치 및 PVC Bound를 확인한다. |
| `backend.yaml`, `mlflow.yaml`, `feedback.yaml` | 해당 서비스의 역할만 들어간다. 별도 Secret과 envFrom에도 AWS 정적 키, 세션 토큰, AWS_PROFILE, RustFS 설정을 넣지 않는다. |
| `delta.yaml`, `spark-operator.yaml` | S3A의 Web Identity와 SDK v2 STS 의존성을 확인한다. Driver에만 필요한 Kubernetes RBAC를 연결한다. Executor는 같은 서비스 역할을 쓰는 별도 `team5-<서비스 키>-executor` SA다. Spark Operator 웹훅과 [Executor SA 설정](https://spark.apache.org/docs/latest/running-on-kubernetes.html)을 확인한다. SparkApplication의 suspend는 유지한다. |
| `day-close.yaml`, `redis-consumer.yaml` | 일 마감 Job의 초기화·실행 컨테이너와 Redis 재구축 템플릿에 각각 역할을 설정한다. 상태 확인용 redis-db0-probe에는 부여하지 않는다. |
| `airflow.yaml`, 선택적 `airflow-task.yaml` | quality-read, training-register, model-promote 세 역할이 모두 있어야 Airflow가 생성된다. KubernetesExecutor의 실제 Task Pod별 SA를 확인한다. 일반 Scheduler에는 S3 역할이 없다. 일 마감 Task는 day-close 역할과 승인된 `CLOUD_DAILY_IMAGE` digest가 추가로 필요하다. |

[토큰 주입 코드](../../srcs/terraform/scripts/web_identity.py)는 [Kubernetes projected token](https://kubernetes.io/docs/concepts/storage/projected-volumes/)과 [AWS SDK Web Identity](https://docs.aws.amazon.com/sdkref/latest/guide/access-assume-role-web.html)를 사용한다. audience는 `sts.amazonaws.com`, 경로는 `/var/run/secrets/aws/token`, 만료 설정은 3,600초다. Kubernetes API 토큰과 구분한다. [Java SDK 제공자](https://docs.aws.amazon.com/java/api/latest/software/amazon/awssdk/auth/credentials/WebIdentityTokenFileCredentialsProvider.html)를 실제 이미지에서 불러올 수 있어야 한다.

**앱 확인 필요** · [일 마감 온라인 게시](../../../data-pipeline/data09/online_commit.py)의 `BOUNDARY_SPARK_PUBLISHER=1` 분기와 [별도 일괄 게시 프로그램](../../../data-pipeline/data09/publication_batch/batch_runner.py)의 `s3_client`는 Spark 설정에서 키를 직접 읽는다. Cloud에서는 `--spark-publisher` 옵션과 해당 일괄 게시 프로그램을 보류한다. 일 마감은 기본 boto3 경로와 승인된 이미지로 검증한다. PostgreSQL 백업은 [전용 버킷·인스턴스 프로필](pgbackrest.md) 경로를 그대로 사용한다.

## 권한 범위 입력

- `identity_services`는 명시적 선택 목록이다. 실제 활성화할 키만 지정한다. identity는 데이터 버킷이 준비된 Cloud 환경 전용이다.
- `identity_scope.run`은 스트리밍·마감·품질·인기 목록에 사용되는 고정 실행 ID다. `trial`은 신규 후보 및 승격 작업의 고정 ID다. 두 값은 필수다. Airflow가 생성한 실제 ID와 맞춘다. 실행마다 자동 변경되지 않는다. 동시에 여러 run 또는 trial을 쓰는 경우 현재 단일 범위로는 지원되지 않는다.
- `feedback_run`과 `feedback_checkpoint`의 기본값은 현재 피드백 매니페스트의 feedback-bronze-1216과 feedback-6ac79500이다.
- `serving`은 rec_model 또는 conversion_model별로 승인된 trial과 version 쌍의 배열이다. 롤백 시 필요한 이전 버전과 신규 버전을 함께 등록한 후 포인터를 교체한다. `fallback_versions`는 run 아래 허용한 인기 목록 버전만 지정한다. backend-read는 허용 모델이나 인기 목록이 없으면 계획을 중단한다. 업무 정책은 6,144자 초과 시 차단한다.
- 사용자 입력에는 경로나 와일드카드를 넣지 않는다. 10월 입력 Parquet, 별도 학습 원본, Redis의 재개용 쓰기 등 미확정 경로는 허용하지 않았다. 실제 요구가 확인되면 해당 역할에만 추가한다.

## Pod 적용 예시

아래는 Ansible 템플릿 조각이다. `iam`은 출력 맵에서 선택한 항목이다. 한 Pod에 업무 SA를 하나만 사용한다. 공유 SA인 team5-spark-driver는 교체하고 새 SA에 필요한 Kubernetes RBAC도 별도로 연결한다. 기본 Namespace를 바꿀 경우 Terraform 신뢰 조건도 함께 변경한다.

~~~yaml
spec:
  serviceAccountName: "{{ iam.service_account }}"
  volumes:
    - name: aws-sts
      projected:
        sources:
          - serviceAccountToken:
              audience: "{{ iam.audience }}"
              expirationSeconds: 3600
              path: token
  containers:
    - name: workload
      volumeMounts:
        - name: aws-sts
          mountPath: /var/run/secrets/aws
          readOnly: true
      env:
        - {name: AWS_ROLE_ARN, value: "{{ iam.role_arn }}"}
        - {name: AWS_WEB_IDENTITY_TOKEN_FILE, value: "{{ iam.token_file }}"}
        - {name: AWS_REGION, value: "{{ iam.region }}"}
        - {name: AWS_DEFAULT_REGION, value: "{{ iam.region }}"}
        - {name: AWS_EC2_METADATA_DISABLED, value: "true"}
~~~

CSI Controller는 IMDS에 의존하지 않는 리전·VPC 탐색 설정을 별도로 확인한다. Web Identity를 쓰는 각 컨테이너에 필요한 볼륨과 환경변수만 주입한다. 파드 생성자가 다른 업무 SA를 선택하지 못하도록 Admission 또는 Namespace 경계를 마련한다. [Kubernetes RBAC 주의점](https://kubernetes.io/docs/concepts/security/rbac-good-practices/)

## 실제 배포 전 확인

- [ ] 잘못된 issuer, sub, aud의 STS 교환은 거부되고 정상 Pod의 호출 주체는 기대한 Role이다. 장시간 실행 중 토큰 갱신과 Executor 재생성을 확인한다.
- [ ] 허용 파일, 다른 run, 미승인 버전, OIDC 변경 시도를 분리해서 검증한다. 모의 테스트는 최종 AWS 권한 평가를 대신하지 않는다.
- [ ] 최초 후보 등록과 첫 마감 게시에서 없는 객체 판별을 확인한다. [모델 게시](../../../mlops/model_versions.py), [후보 등록](../../../ml/trial_registry.py), [인기 목록 게시](../../../data-pipeline/data09/publish_fallback_popularity.py)는 404를 처리한다. [S3 GetObject](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObject.html)는 ListBucket 권한이 없으면 누락 객체에 403을 반환할 수 있다. 403 전체를 누락으로 처리하거나 버킷 전체 목록 권한을 열지 않는다.
- [ ] Delta 쓰기·재시작, S3A 목록 및 멀티파트, MLflow Artifact, CSI 볼륨 생성과 삭제를 확인한다. IAM 관리자에게 Provider 조회, 역할·정책 생성과 읽기·태깅·버전 관리·연결·분리·삭제 권한이 있는지도 별도 검증한다.

## 구매 전환 예측 워커

`backend-read`를 포함하면 `conversion-request-worker.yaml`도 출력한다.
워커는 AWS Kafka 3대와 내부 backend 서비스를 사용하며 별도 IAM 역할은 필요 없다.
GitOps의 워커 이미지가 바뀌면 `scripts/render.py`의 태그와 digest를 함께 대조한다.

#432 서비스 배포 단계에서 Kafka 토픽 두 개, `team5-dockerhub`, `recommendation-token`,
backend의 구매 전환 모델 준비를 확인한 뒤 해당 YAML을 적용한다.
기존 요청도 처리하므로 모델이 준비되기 전에 워커를 시작하지 않는다.
live-redis-consumer의 `--prediction-topic rec_conversion_request` 설정을 확인한다.
상품 조회·장바구니 동작 후 `conversion.prediction`의 web / ok 기록과
워커 9108 포트의 stored_total 증가, 파티션별 lag 및 실패 토픽 증가 여부를 확인한다.

## Live Decision

Cloud의 [Python 판정기](../../srcs/kubernetes/overlays/cloud/live-decision.yaml)는 [GitOps 전환본](https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps/blob/686ab0e/apps/live-decision/deployment.yaml)의 이미지, 명령, Recreate 전략 및 복제본 1개를 유지한다. 자동 동기화는 하지 않는다. #432에는 이번 렌더링의 `live-decision.yaml`과 [`live-redis-consumer.yaml`](../../srcs/kubernetes/overlays/cloud/live-redis-consumer.yaml)을 함께 전달한다. 이전 `live-spark-decision.yaml`은 사용하지 않는다.

- `CLOUD_LIVE_RUN_ID`를 지정하면 S3나 IAM 없이도 생성한다. 미지정 시 검증된 `binding.scope.run`을 사용한다. 둘 다 없으면 생략한다. 렌더링한 Backend의 `REC_FALLBACK_LIVE_RUN_ID`에는 판정기와 소비자에 지정한 실시간 실행 ID가 들어간다. 배포 전 발행자의 RUN_ID와 세 값이 같은지 확인한다. 재생용 `REPLAY_RUN_ID`는 기존 IAM 범위를 유지한다. 리플레이와 다르면 별도로 지정한다. 실행 ID는 소문자 또는 숫자로 시작하고 영문 소문자, 숫자, 하이픈만 허용한다. 중복 판정 보존 시간은 10,800초다.
- #432는 Kafka 사설 브로커 3대에 입력 `rec_behavior_live`와 출력 `rec_behavior_live_clean`을 각각 6파티션으로 준비한다. 입력은 LogAppendTime, 하위 소비자는 read_committed를 사용한다. 상태 토픽 `live-judge-<RUN_ID>`는 1파티션, 복제 3, cleanup.policy=compact, min.insync.replicas=2로 생성하고 ISR 2 이상을 확인한다. 토픽은 Pod 기동 전에 생성한다.
- #432는 Kafka 토픽과 `frontend-env` 준비 후 소비자 1개를 배포한다. 판정기와 같은 실행 ID와 브로커 3대를 사용하며 `rec_behavior_live_clean`을 읽는다. `--live-action-clock`으로 Redis DB 1을 선택하고 오프셋은 Kafka에 저장한다. 재생용 DB 0과 분리한다. 이벤트 입력 후 `DATA06_LATENCY`, `DATA06_REDIS_APPLIED` 로그와 구매 전환 요청 토픽 `rec_conversion_request`을 확인한다.
- 기존 실시간 Spark Deployment와 파드가 모두 0인지 확인한다. 새 Kafka에서는 빈 토픽으로 시작한다. 기존 데이터가 있으면 쓰기를 멈추고 [GitOps 인계 절차](https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps/blob/686ab0e/apps/live-decision/README.md)를 따른다. 상시 Pod에 인계 인자를 넣지 않는다. LIVE_READY와 테스트 이벤트의 LIVE_COMMITTED를 확인한다.
- `TF_VAR_identity_services`에서 `live-decision`을 제외한다. 전용 S3 정책, IAM 역할, Driver 및 Executor SA가 필요 없다. 기존 영구 identity에 해당 역할이 있으면 보호된 리소스 변경을 별도 검토한다. 이전 역할을 자동으로 삭제하지 않는다. 별도 배치용 `spark-decision`의 suspend는 유지한다.
