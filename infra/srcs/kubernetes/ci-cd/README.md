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
3. `onprem` 클라우드에서 파드를 순차 실행한다. 11월 재현용 비공개 베이스 이미지를 받는 `dockerhub-pull`은 읽기 전용 계정과 토큰으로 등록한다. 게시할 때만 별도 `dockerhub-push`가 필요하다. 두 자격 증명 모두 Jenkins의 Username with password 형식을 사용한다.
4. 첫 수동 실행으로 기준점을 만든 후 2분마다 변경을 확인한다. 게시 기본값은 꺼짐이다. 게시를 허용한 환경에서만 `CI_PUBLISH_ENABLED=true`를 설정하고 첫 전체 게시에는 `FULL_REBUILD`를 사용한다. 소스 브랜치에 이 파일들이 병합되어 있어야 한다.

[검사 범위와 실패 처리](dispatcher/README.md) · [빌드 대상 9종](build/README.md)

## 배포와 복구

신규 클러스터에서는 `kubectl apply -k infra/srcs/kubernetes/ci-cd/argocd`로 Argo CD를 설치한다. CRD가 준비되면 `kubectl apply -f infra/srcs/kubernetes/ci-cd/argocd/apps/`로 Application을 등록한다. 기존 환경에서는 적용 전 현재 Application의 이미지와 패치를 비교해 유지한다.

- CI는 [기존 배포 스크립트](argocd/deploy-image.sh)를 호출하지 않는다. 아래 설명은 별도 CD에서 사용할 세 Application에 해당한다. CI 잡에는 배포용 SSH 키를 연결하지 않는다.
- [프론트](argocd/apps/frontend.yaml)와 [백엔드](argocd/apps/backend.yaml)는 Kustomize 이미지 값을 바꾼다. [Airflow](argocd/apps/airflow.yaml)는 `airflow-worker-release`의 `image`와 `gitCommit`을 함께 바꾼다. 학습 작업을 실행하는 파드에 사용할 설정이다. Application을 읽은 뒤 리소스 버전을 검사하는 JSON Patch로 해당 항목만 갱신한다. 버전 충돌이 발생하면 sync를 중단한다.

배포 전에 기존 이미지와 커밋을 기록한다. 배포 후에는 Jenkins 로그의 커밋과 게시 태그, 아래 조회 결과, 웹 `/store/`와 추천 API 응답을 대조한다.

```sh
kubectl -n argocd get applications -o custom-columns=APP:.metadata.name,BRANCH:.spec.source.targetRevision,REV:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status
kubectl -n default get deploy frontend backend -o custom-columns=APP:.metadata.name,READY:.status.readyReplicas,IMAGES:.spec.template.spec.containers[*].image
kubectl -n default get configmap airflow-worker-release -o yaml
```

`Healthy`여도 `OutOfSync`이면 `argocd app diff <앱 이름>`으로 다른 리소스를 확인한다. 복구할 때는 이전에 검증한 이미지 태그를 다시 지정하고 Airflow는 해당 커밋도 함께 복원한다. 변경 범위를 확인한 뒤 해당 앱만 동기화하고 위 검사를 반복한다.
