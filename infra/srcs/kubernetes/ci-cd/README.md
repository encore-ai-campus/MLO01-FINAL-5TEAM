# On-Premises CI/CD

[통합 CI](dispatcher/Jenkinsfile)는 `dev` 변경을 한 번 감지하고 서비스별 검사와 이미지 빌드를 선택한다. 게시가 활성화되면 Docker Hub의 `seonghyeonjo2/final-project`에 게시하고 검증된 digest를 배포 후보로 저장한다. Argo CD 실행은 별도 단계로 분리한다.

## 배포 설정 검사

체크아웃 직후 [서비스 설정 검사](config/README.md)를 통과해야 이미지 빌드로 넘어간다. 프론트·백엔드 일반 설정은 Kustomize에서 생성하고, 외부 Secret은 참조와 키 이름만 관리한다. 기존 실행을 이어갈 때에는 샘플과 실행별 ConfigMap을 구분한다.

배포 전 [이미지와 실행 설정 대조 기록](config/versions.md)에서 이미지에 포함된 코드와 실행별 마운트가 다른 서비스를 확인한다.

## Jenkins 준비

1. `k8s-02`에 UID·GID 1000으로 쓸 수 있는 `/var/lib/jenkins-ci`를 준비한다. `jenkins-home`은 이 노드에 연결된 10Gi 로컬 볼륨이다.
2. `ci-cd` 네임스페이스에 `jenkins-admin` Secret의 `password` 키를 준비한다. 비밀번호와 개인키는 Git에 저장하지 않는다.
3. 저장소 루트에서 아래 명령을 실행하고 [Jenkins](http://127.0.0.1:8088)에 접속한다.

```sh
kubectl apply -f infra/srcs/kubernetes/ci-cd/jenkins.yaml
kubectl -n ci-cd rollout status deployment/jenkins
kubectl -n ci-cd port-forward svc/jenkins 8088:8080
```

[설치 YAML](jenkins.yaml)의 플러그인 목록은 파드 시작 시 `install-plugins`가 읽는다. 기존 설치에서 목록만 변경하면 실행 중인 파드는 유지된다. 진행 중인 빌드가 끝난 뒤 컨트롤러를 재시작하고 설치 로그를 확인한다.

## Jenkins 잡과 이미지

1. 통합 CI용 **Pipeline script from SCM** 잡 하나에 저장소 `https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git`, 브랜치 `*/dev`, Script Path `infra/srcs/kubernetes/ci-cd/dispatcher/Jenkinsfile`을 설정한다. shallow clone은 끈다. 신뢰하는 브랜치만 빌드한다.
2. 기존 잡에 따로 지정한 Poll SCM과 자동 실행 트리거를 확인하고 전환 시 중복을 해제한다. [프론트](frontend/Jenkinsfile)·[백엔드](backend/Jenkinsfile)·[ML](ml/Jenkinsfile) 파일은 수동 검사와 로컬 이미지 빌드만 수행한다. 기존 잡에 저장된 트리거는 파일 수정만으로 즉시 반영되지 않는다.
3. `onprem` 클라우드에서 파드를 순차 실행한다. 11월 재현용 베이스 이미지와 [API·ML 비교용 이미지](dispatcher/README.md#api와-학습-모델-호환성)를 받는 `dockerhub-pull`은 읽기 전용 계정과 토큰으로 등록한다. 게시할 때만 별도 `dockerhub-push`가 필요하다. 두 자격 증명 모두 Jenkins의 Username with password 형식을 사용한다.
4. 첫 수동 실행으로 기준점을 만든 후 2분마다 변경을 확인한다. 게시 기본값은 꺼짐이다. 게시를 허용한 환경에서만 `CI_PUBLISH_ENABLED=true`를 설정하고 첫 전체 게시에는 `FULL_REBUILD`를 사용한다. 소스 브랜치에 이 파일들이 병합되어 있어야 한다.

[검사 범위와 실패 처리](dispatcher/README.md) · [빌드 대상 10종](build/README.md)

## 배포와 복구

일 배치 제어를 처음 전환할 때는 [전용 파드 템플릿과 ConfigMap 준비 순서](dispatcher/README.md#일-배치-제어-이미지)를 먼저 확인한다.

신규 클러스터에서는 `kubectl apply -k infra/srcs/kubernetes/ci-cd/argocd`로 Argo CD를 설치한다. CRD가 준비되면 `kubectl apply -f infra/srcs/kubernetes/ci-cd/argocd/apps/`로 Application을 등록한다. 기존 환경에서는 적용 전 현재 Application의 이미지와 패치를 비교해 유지한다.

CI는 `.ci-results/candidate.json`을 보관하고 종료한다. 별도 CD에서 성공한 Jenkins 실행의 아티팩트를 받아 사용한다. CI 잡에는 배포용 SSH 키를 연결하지 않는다.

| Application | 후보의 이미지 키 | 태그의 커밋 길이 | 변경할 대상 |
| --- | --- | --- | --- |
| [frontend](argocd/apps/frontend.yaml) | `web` | 7자리 | `copy-static`, `django` |
| [backend](argocd/apps/backend.yaml) | `api` | 7자리 | `fastapi` |
| [airflow](argocd/apps/airflow.yaml) | `ml-train` | 40자리 | `airflow-worker-release`의 `image`, `gitCommit` |

저장소 루트에서 아래 명령은 SSH 없이 후보의 이미지 주소만 출력한다.

```sh
python3 infra/srcs/kubernetes/ci-cd/argocd/image_release.py resolve frontend --candidate .ci-results/candidate.json
```

[배포 스크립트](argocd/deploy-image.sh)는 `deploy-image.sh <Application> --candidate <파일>`로 호출한다. 한 번에 표의 한 Application만 패치하고 동기화한다. 후보에 함께 기록된 장바구니·구매 전환 워커는 이 단계의 배포 대상에서 제외한다. ML 이미지는 [재학습 상태 확인과 교체 절차](config/README.md#재학습-중-ml-이미지-교체-보류)를 거친다. 새 DAG 두 개를 먼저 반영하고 스케줄러와 학습 태스크가 같은 공유 볼륨을 사용하는지 확인한다.

후보의 대상과 커밋, 저장소와 역할, 64자리 SHA-256을 검사한다. CI가 게시한 `태그@sha256:…`를 그대로 전달하며 태그만 있는 입력은 거절한다. 직접 주소를 넘기는 `deploy-image.sh <Application> <전체 이미지 주소>` 방식은 후보 파일과 커밋을 대조할 수 없으므로 검증된 기록을 사용한다.

ML 배포는 [Airflow 동기화 범위](config/README.md#airflow-동기화-범위)를 먼저 확인한다. 기존 비교 예외와 중복 패치가 남아 있으면 해당 릴리스는 중단된다.

CD 에이전트에는 Python 3과 SSH 클라이언트가 필요하다. Application의 `dev` 원본과 리소스 버전을 확인한 뒤 Kustomize 패치를 변경한다. 프론트·백엔드는 기존에 같은 역할에 지정된 이미지 재정의 한 건만 함께 제거한다. 중복되거나 형식이 다르면 중단한다. 컨테이너 순서가 바뀌면 이름 검사에서 렌더링이 실패하므로 [패치 대상](argocd/image_release.py)도 함께 갱신한다.

배포 전에 기존 이미지와 커밋을 기록한다. 배포 후에는 Jenkins 로그의 커밋과 게시 태그, 아래 조회 결과, 웹 `/store/`와 추천 API 응답을 대조한다.

```sh
kubectl -n argocd get applications -o custom-columns=APP:.metadata.name,BRANCH:.spec.source.targetRevision,REV:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status
kubectl -n default get deploy frontend backend -o custom-columns=APP:.metadata.name,READY:.status.readyReplicas,IMAGES:.spec.template.spec.containers[*].image
kubectl -n default get configmap airflow-worker-release -o yaml
```

`Healthy`여도 `OutOfSync`이면 `argocd app diff <앱 이름>`으로 다른 리소스를 확인한다. 복구할 때는 이전에 검증한 digest 포함 이미지 주소를 다시 지정하고 Airflow는 해당 커밋도 함께 복원한다. 변경 범위를 확인한 뒤 해당 앱만 동기화하고 위 검사를 반복한다.
