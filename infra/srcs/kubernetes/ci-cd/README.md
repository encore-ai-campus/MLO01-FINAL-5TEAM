# On-Premises CI/CD

Jenkins는 `dev`에서 체크아웃한 커밋을 테스트하고 통과한 이미지를 Docker Hub의 `seonghyeonjo2/final-project`에 게시한다. Argo CD의 세 Application은 모두 `dev`에서 배포 YAML을 읽는다. 배포할 이미지 태그는 Jenkins가 Application에 별도로 지정하며 Git에 다시 커밋하지 않는다.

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

## 잡과 이미지

각 잡에서 **Pipeline script from SCM**을 선택하고 저장소 브랜치를 `*/dev`로 설정한다. Script Path는 아래 링크의 파일 경로 앞에 `infra/srcs/kubernetes/ci-cd/`를 붙인다. 빌드 에이전트는 Kubernetes 클라우드 `onprem`에서 실행된다.

| Script Path 뒷부분 | 게시 전 검사 | 이미지 태그 |
| --- | --- | --- |
| [frontend/Jenkinsfile](frontend/Jenkinsfile) | Django 상품 화면·오류, PostgreSQL 조회, Chromium 화면 이동 | `web-sha-<커밋 앞 7자리>` |
| [backend/Jenkinsfile](backend/Jenkinsfile) | 추천, 구매 전환, 화면 상태·쿠폰, 빌드 이미지 HTTP 응답 | `api-sha-<커밋 앞 7자리>` |
| [ml/Jenkinsfile](ml/Jenkinsfile) | 추천·구매 전환 테스트, 이미지에서 학습 모듈 불러오기 | `ml-train-sha-<커밋 40자리>` |

웹과 API는 첫 잡 실행 후 Jenkinsfile의 Poll SCM 설정으로 2분마다 변경을 확인한다. ML을 같은 주기로 실행하려면 잡에서 Poll SCM을 `H/2 * * * *`로 설정한다. 게시용 Jenkins 자격 증명은 `dockerhub-push`이며 이미 게시한 태그는 유지한다.

## 배포와 복구

신규 클러스터에서는 `kubectl apply -k infra/srcs/kubernetes/ci-cd/argocd`로 Argo CD를 설치한다. CRD가 준비되면 `kubectl apply -f infra/srcs/kubernetes/ci-cd/argocd/apps/`로 Application을 등록한다. 기존 환경에서는 적용 전 현재 Application의 이미지와 패치를 비교해 유지한다.

- `ARGOCD_DEPLOY_ENABLED`가 `true`일 때만 이미지 게시 후 [배포 스크립트](argocd/deploy-image.sh)를 실행한다. 이 값을 끄면 테스트와 게시까지 진행한다.
- Jenkins에 SSH 키 `argocd-deploy-ssh`와 확인된 호스트 키 파일 `argocd-deploy-known-hosts`를 등록한다. 스크립트는 `192.168.0.228`에서 Argo CD CLI로 지정한 앱을 동기화한다.
- [프론트](argocd/apps/frontend.yaml)와 [백엔드](argocd/apps/backend.yaml)는 Kustomize 이미지 값을 바꾼다. [Airflow](argocd/apps/airflow.yaml)는 `airflow-worker-release`의 `image`와 `gitCommit`을 함께 바꾼다. 학습 작업을 실행하는 파드에 사용할 설정이다. Application을 읽은 뒤 리소스 버전을 검사하는 JSON Patch로 해당 항목만 갱신한다. 버전 충돌이 발생하면 sync를 중단한다.

배포 전에 기존 이미지와 커밋을 기록한다. 배포 후에는 Jenkins 로그의 커밋과 게시 태그, 아래 조회 결과, 웹 `/store/`와 추천 API 응답을 대조한다.

```sh
kubectl -n argocd get applications -o custom-columns=APP:.metadata.name,BRANCH:.spec.source.targetRevision,REV:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status
kubectl -n default get deploy frontend backend -o custom-columns=APP:.metadata.name,READY:.status.readyReplicas,IMAGES:.spec.template.spec.containers[*].image
kubectl -n default get configmap airflow-worker-release -o yaml
```

`Healthy`여도 `OutOfSync`이면 `argocd app diff <앱 이름>`으로 다른 리소스를 확인한다. 복구할 때는 이전에 검증한 이미지 태그를 다시 지정하고 Airflow는 해당 커밋도 함께 복원한다. 변경 범위를 확인한 뒤 해당 앱만 동기화하고 위 검사를 반복한다.
