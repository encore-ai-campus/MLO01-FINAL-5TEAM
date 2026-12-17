# Spark Operator 전환 후보

현재 단계는 로컬 검증이다. GitHub dev 병합과 장애 검증 종료 전에는 클러스터에 적용하지 않는다.
Kubeflow Spark Operator 2.6.1의 기반 Spark는 4.2.1이고 두 작업은 4.2.0을 유지한다.
[공식 테스트 범위](https://github.com/kubeflow/spark-operator#version-matrix)는 Kubernetes 1.32~1.35다.
1.36.7은 실제 기동과 재제출 시험이 필요하다. Helm 릴리스를 별도로 설치하지 않는다.

## 배포 단위

| Argo CD 앱 | 원본 | 대상 |
| --- | --- | --- |
| spark-operator | 공식 차트 2.6.1과 dev의 values.yaml | spark-operator 및 default 작업 계정, 클러스터 CRD와 webhook |
| spark-decision | streaming/decision.yaml 한 파일 | default의 spark-decision-operator |
| spark-delta | streaming/delta.yaml 한 파일 | default의 delta-loader-operator |

세 앱 모두 수동 동기화한다. 자동 삭제와 자가 복구는 켜지 않는다. webhook이 발급한 caBundle만 차이 비교에서 제외한다.
기존 12월 15일 드라이버·실행기 검사 및 복구 작업 YAML의 spark-stream-sha-38d0e69 다이제스트를 후보로 고정했다.
전환 직전 운영 이미지, 자원, Kafka 주소, 실행 ID와 체크포인트를 대조하고 차이가 있으면 중단한다.
별도 준비된 default의 team5-dockerhub, delta-rustfs-credentials, redis-consumer-run, delta-storage, delta-state PVC를 참조한다.
이 앱은 기존 데이터 리소스나 Redis 컨슈머를 생성하지 않는다.

## 로컬 검증

저장소 루트의 Linux 환경에서 Helm 3, Python 3, PyYAML과 jsonschema를 사용한다.
검증 파일은 임시 디렉터리에 만든다. 클러스터 연결은 필요 없다.

```bash
set -e
d=$(mktemp -d)
export SPARK_HELM_RENDER="$d/render.yaml" ARGO_APPLICATION_CRD="$d/argo.yaml"
curl -fsSL https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.4/manifests/crds/application-crd.yaml -o "$ARGO_APPLICATION_CRD"
helm template spark-operator spark-operator --repo https://kubeflow.github.io/spark-operator --version 2.6.1 -n spark-operator --include-crds --kube-version 1.36.7 -f infra/srcs/kubernetes/spark-operator/values.yaml > "$SPARK_HELM_RENDER"
python3 -B -m unittest discover -s infra/test -p '*_test.py'
```

## 승인 후 배포 순서

1. dev에 해당 경로와 파일이 있는지 확인한다. Argo CD의 저장소 접근, default 프로젝트의 클러스터 리소스 권한, 동일 이름의 기존 CRD·계정·릴리스 소유자를 확인한다. 충돌 시 중단한다.
2. 저장소 루트에서 아래 한 파일만 등록한다. Argo CD에서 spark-operator의 차이를 검토하고 수동 Sync한다. 다른 앱의 운영 패치를 보호하기 위해 전체 apps 디렉터리는 재적용하지 않는다.

```bash
kubectl apply -f infra/srcs/kubernetes/ci-cd/argocd/apps/spark-operator.yaml
```

3. CRD Established, Controller·Webhook 준비 및 인증서 주입을 확인한다. 서버 검증과 Pi 시험을 수행한다.

```bash
kubectl wait --for=condition=Established crd/sparkapplications.sparkoperator.k8s.io --timeout=90s
kubectl -n spark-operator get pods
kubectl apply --dry-run=server -f infra/srcs/kubernetes/spark-operator/streaming/
kubectl apply -f infra/srcs/kubernetes/spark-operator/test/pi.yaml
kubectl -n default get sparkapplication team5-spark-pi -w
```

4. COMPLETED와 드라이버 로그의 Pi 값을 확인한다. 이후 격리 시험을 통과하면 spark-decision.yaml과 spark-delta.yaml을 각각 등록하고 suspend=true를 확인한 다음 수동 Sync한다. Pi는 Argo CD 동기화 범위에 포함되지 않는다.

## 일 마감 연동

기존 boundary_runner.py 명령에 전환 후 `--state-application delta-loader-operator`를 추가한다. 기존 `--state-pod` 및 `--state-container driver`는 제거한다.
수동 증빙 조회 때마다 SparkApplication과 실행 중인 드라이버의 제출 ID·라벨·컨테이너 준비 상태를 대조한다. 일치하지 않으면 Job 제출을 보류한다. 반복 확인에는 `--watch`를 사용한다.
실행 계정에는 SparkApplication과 Pod 조회 및 pods/exec 권한이 필요하다. 기존 Deployment로 복구하면 옵션을 제거한다. 자동 모드는 이 조회 경로를 사용하지 않는다.

## 전환 전 확인

- 두 streaming YAML은 최초 등록 시 제출을 보류한다. 실행 중인 리소스에 이 파일을 다시 적용하면 suspend로 파드가 종료될 수 있다.
- 기존 spark/resources.yaml과 두 Deployment의 인수에서 자원값을 옮겼다. 이후 원본 변경은 자동 반영되지 않는다. 운영 이미지 다이제스트와 실제 자원 설정을 다시 대조한다.
- 격리 시험에는 사본을 쓴다. 실행 ID, 토픽, delta-state PVC, delta-storage의 세 테이블과 체크포인트, decision의 직접 지정 체크포인트를 모두 시험 전용으로 분리한다. 운영 경로를 공유하지 않는다.
- 시험 사본에서만 suspend를 false로 바꾼다. 생성된 드라이버의 실행 인수에서 $(RUN_ID)와 Kafka 변수 치환, /opt/data06/stream.py 실행, 양쪽 파드의 JCEKS와 core-site.xml 마운트, 두 실행기의 배치와 메모리를 확인한다.
- 기존 client 모드 드라이버 Service나 고정 주소를 사용하지 않는다. 모니터링과 장애 대응 스크립트의 기존 Deployment 이름 의존성을 확인한다.
- 시험 드라이버 장애 후 재제출과 체크포인트 재개, Kafka 오프셋, Delta 중복·누락을 확인한다. 자동 재시도 소진 시 수동 점검한다.

## 운영 전환과 복구

재생을 멈추고 처리 잔량과 마지막 커밋을 확인한다. 기존 설정과 오프셋을 기록하고 자동 복구·GitOps가 이전 작업을 다시 만들지 않도록 조율한다.
spark-decision과 delta-loader를 한 작업씩 전환한다. 해당 Deployment를 0으로 줄이고 드라이버와 실행기 종료를 확인한 후 해당 작업만 Git에서 suspend=false로 변경하고 병합 후 수동 Sync한다.
같은 토픽이나 체크포인트에 두 작업을 동시에 실행하지 않는다. 복구 시 해당 작업의 suspend=true를 Git에 반영하고 수동 Sync하여 중지한 뒤 모든 파드 종료와 마지막 커밋을 확인한 뒤 기존 Deployment를 원래 복제 수로 복원한다.
PVC, 체크포인트, Secret은 삭제하지 않는다.
