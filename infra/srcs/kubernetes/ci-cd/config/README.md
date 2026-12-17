# 배포 설정 검사

Jenkins는 체크아웃한 커밋의 [필수 설정 목록](contracts.yaml)과 Kubernetes YAML을 이미지 빌드 전에 대조한다. 검사기에는 클러스터 접속 권한이 필요 없다. 이 폴더에는 Secret 원문, 실제 인증 파일, 운영 중인 실행의 오프셋을 넣지 않는다.

| 수동 검사 잡 | 검사 그룹 | 검사 대상 |
| --- | --- | --- |
| frontend | frontend | Django, 장바구니 워커, 화면 시계, 압축 포맷 |
| backend | backend, pipeline | FastAPI, 순위 판정 파일 해시, 구매 전환 워커, Redis 컨슈머, Spark, Delta, 재생기, 일 마감 |
| ml | airflow | Airflow 서버, 태스크 파드, 학습 이미지와 Git 커밋, MLflow |

[통합 CI](../dispatcher/Jenkinsfile)는 변경에 따른 서비스 테스트에 앞서 네 검사 그룹의 배포 설정을 모두 대조한다. 수동 backend 검사에는 공통 파이프라인 설정을 포함한다. 이 검사는 Kafka 메시지를 발행하거나 재생·학습을 시작하지 않는다.

[이미지 버전과 실행별 차이](versions.md)에서 기본 YAML의 digest, 외부 코드 ConfigMap, 로컬 점검 기록과 대조하는 방법을 확인한다.

## 설정을 바꾸는 위치

- [프론트](../../frontend/kustomization.yaml)와 [백엔드](../../backend/kustomization.yaml)의 일반 설정은 `configMapGenerator.literals`에서 바꾼다. Kustomize가 내용에 따라 이름을 생성하고 Deployment 참조도 갱신한다. 각각 디렉터리 전체를 `-k`로 렌더링한다. 개별 deployment.yaml에는 해시가 없는 생성 전 이름이 들어 있다.
- 화면은 `SCREEN_BEHAVIOR_SCOPE=live`로 실시간 행동을 전송한다. 백그라운드 재생 시계를 따르는 환경에서만 `auto`를 선택한다. 프론트와 Redis 컨슈머의 관심 상품 포맷은 `compressed`로 맞춘다.
- FastAPI의 기존 모델용 파일은 [ranking-selection.yaml](../../backend/ranking-selection.yaml)에서 읽는다. 파일 교체 시 조회 경로, ConfigMap 이름, 실제 파일의 SHA-256을 함께 검사한다. 새 모델의 자체 판정 파일은 모델 묶음이 관리한다.
- [pipeline-config](../../onprem/pipeline-config.yaml)에 데이터 파이프라인의 Kafka 브로커, 저장 형식, 구매 전환 워커 주소·토픽·소비자 그룹을 둔다. 이 리소스는 세 Argo CD 앱의 관리 범위 밖이다. 이 변경을 배포할 때에는 워커와 기본 데이터 서비스가 기동하기 전에 같은 네임스페이스에 준비한다. 일반 설정을 바꾸어도 기존 프로세스의 환경변수는 유지되므로 재생 중인 작업은 전환 시간을 별도로 정한다.
- `frontend-env`와 `backend-env`에는 현재 앱에서 읽는 DB·Redis·Kafka 접속 설정과 인증 정보를 유지한다. `recommendation-token`, `delta-rustfs-credentials`, Airflow·MLflow Secret도 별도로 관리한다. 새 공개 설정과 Secret에 같은 이름의 변수를 중복 정의하지 않는다.

## 로컬 확인

저장소 루트의 Python 가상환경에서 실행한다. kubectl이 설치되어 있으면 테스트에서 로컬 Kustomize 결과까지 확인한다.

```sh
python -m pip install -r infra/srcs/kubernetes/ci-cd/dispatcher/requirements.txt
python infra/srcs/kubernetes/ci-cd/config/check.py
python -m unittest discover -s infra/srcs/kubernetes/ci-cd/config/tests -v
kubectl kustomize infra/srcs/kubernetes/frontend
kubectl kustomize infra/srcs/kubernetes/backend
```

기본 검사는 Git에 선언한 참조만 확인한다. 외부에서 관리하는 Secret의 키 목록을 받으면 `--secret-keys`로 추가 대조한다. 파일은 Secret 이름과 키 이름 배열만 가진 YAML 매핑이다. 예를 들어 `recommendation-token: [recommendation_token]`과 같은 행을 그룹에 필요한 모든 Secret에 대해 작성한다. Jenkins에서 `CONFIG_SECRET_KEYS_FILE`에 에이전트가 읽을 수 있는 목록 파일 경로를 지정하면 같은 검사를 적용한다. 실제 값, 인코딩한 값, kubectl이 출력한 Secret 객체를 전달하지 않는다. 키의 유효성과 인증 성공 여부는 배포 환경에서 따로 확인한다.

## 재생 실행 선택

[redis-consumer-run](../../onprem/redis-consumer-run.yaml)은 새 샘플 실행용이다. 공용 재생을 이어갈 때에는 실행 전용 ConfigMap을 사용한다. 실행 ID, 원본·정제 토픽, 배속, 이벤트 ID 보존 시간과 토픽별 시작 오프셋을 같은 파일에서 관리한다. 두 토픽의 파티션 번호는 0부터 연속이고 동일해야 한다. 보존 시간(초)을 배속으로 나눈 값이 600초를 초과해야 한다.

다음 명령은 기존 실행의 공개 설정 파일을 확인하고 세 Deployment용 Kustomize 전략적 병합 패치를 **표준 출력에만** 만든다. `run.yaml`은 해당 실행의 ConfigMap 파일로 지정한다.

```sh
python infra/srcs/kubernetes/ci-cd/config/check.py pipeline --run-config run.yaml --patch spark-decision
python infra/srcs/kubernetes/ci-cd/config/check.py pipeline --run-config run.yaml --patch delta-loader
python infra/srcs/kubernetes/ci-cd/config/check.py pipeline --run-config run.yaml --patch redis-consumer
```

패치는 실행 설정 참조만 바꾼다. 세 출력은 동일한 설정 파일에서 생성하고 각각 대상 overlay의 patches로 검토한다. 기존 체크포인트, 복구 CronJob, 전용 이미지와 리소스 옵션을 대조한 뒤 전환한다. 실행 중인 드라이버를 중복 기동하거나 재생 Job을 재생성하지 않는다. [기존 nov-full 전용 설정](../../overlays/spark-nov-full/README.md)은 별도 경로로 유지한다.

## 별도 CD에서 Airflow 학습 이미지 변경

CI는 배포 후보를 저장하고 종료한다. 아래 내용은 별도 배포 단계에서 사용한다.

[배포 스크립트](../argocd/deploy-image.sh)는 Argo CD에서 현재 Application을 읽고 [공통 릴리스 검사기](../argocd/image_release.py)로 JSON Patch를 만든다. `ml-train-sha-<40자리 커밋>@sha256:<64자리 해시>` 형식을 확인하고 digest를 유지한다. `airflow-worker-release`의 이미지와 커밋을 함께 갱신한다. 다른 패치의 위치와 내용은 유지한다. 기존 항목이 없으면 추가한다. 기존 항목의 형식이 다르거나 중복되거나 조회 이후 리소스 버전이 달라지면 동기화 전에 중단한다.

ML 배포 에이전트의 Python 컨테이너에는 Python 3과 SSH 클라이언트가 필요하다. 기존 배포 계정으로 `argocd app get airflow -o json`, JSON Patch, sync를 사용할 수 있어야 한다. 실패 시 현재 Application과 대상 커밋을 다시 비교한다. 전체 patches 배열을 덮어쓰지 않는다.
