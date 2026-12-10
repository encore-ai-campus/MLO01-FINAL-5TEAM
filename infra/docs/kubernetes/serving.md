# 쇼핑몰 배포와 외부 접속

On-Premises 클러스터와 데이터 VM이 준비된 뒤 진행합니다. 아래 배포 경로는 `infra/` 기준입니다. 기존 앱 네임스페이스 이름을 셸 변수 `NS`에 지정합니다. 해당 네임스페이스에 앱의 Secret과 모델 볼륨을 준비하고 FastAPI, 프론트, 장바구니 워커를 배포합니다. 외부 시연용 터널은 프론트 Service를 만든 뒤 연결합니다.

## 비공개 Docker Hub 이미지 인증

쇼핑몰은 `web-v1`(Django·정적 파일·장바구니 워커)과 `api-v1`(FastAPI)을 사용합니다. 배포 전 두 태그가 팀 저장소에 게시되어 있어야 합니다. 이미지 인증은 각 앱 네임스페이스에서 한 번 준비합니다. 직접 작성한 Secret 파일은 로컬 `infra/srcs/kubernetes/.secrets/`에 보관합니다.

팀 이미지 `seonghyeonjo2/final-project`를 사용하는 파드는 같은 네임스페이스의 `team5-dockerhub` Secret을 참조합니다. Docker 계정의 **Account settings → Personal access tokens → Generate new token**에서 비공개 저장소를 읽을 수 있는 **Repo Read-only** 권한을 선택합니다. [Docker 토큰 권한](https://docs.docker.com/security/access-tokens/reference/) · [Kubernetes 비공개 레지스트리 인증](https://kubernetes.io/docs/tasks/configure-pod-container/pull-image-private-registry/)

클러스터에 연결된 Linux/WSL 터미널에서 `NS`를 실제 배포 네임스페이스로 지정하고 다음을 실행합니다. 토큰은 입력 프롬프트에 붙여넣습니다. 같은 명령으로 만료된 토큰을 교체할 수 있습니다.

```bash
(
  set -euo pipefail
  : "${NS:?NS에 배포 네임스페이스를 지정하세요}"
  python3 -c '
import base64, getpass, json
token = getpass.getpass("Docker Hub Repo Read-only token: ")
if not token:
    raise SystemExit("Token is empty")
auth = base64.b64encode(("seonghyeonjo2:" + token).encode()).decode()
print(json.dumps({"auths": {"https://index.docker.io/v1/": {"auth": auth}}}))
' | kubectl -n "$NS" create secret generic team5-dockerhub \
      --type=kubernetes.io/dockerconfigjson --from-file=.dockerconfigjson=/dev/stdin \
      --dry-run=client -o yaml | kubectl -n "$NS" apply --server-side -f -
  kubectl -n "$NS" get secret team5-dockerhub -o jsonpath='{.type}{"\n"}'
)
```

마지막 출력은 `kubernetes.io/dockerconfigjson`입니다. 이 Secret은 파드의 초기화·앱 컨테이너와 Airflow 태스크, Spark 판정·Delta 실행기가 이미지를 받을 때 사용합니다.

## FastAPI 백엔드 배포

FastAPI는 `web/recommendation_api`에서 빌드한 `seonghyeonjo2/final-project:api-v1`을 사용합니다. [백엔드 Deployment](../../srcs/kubernetes/backend/deployment.yaml)

프론트와 같은 네임스페이스에 다음 입력을 준비합니다.

- `recommendation-token` Secret의 `recommendation_token` 키에 비어 있지 않은 ASCII 토큰을 저장합니다. Django와 FastAPI는 같은 파일을 읽습니다. Django의 연결 주소는 Deployment에서 `backend:80`으로 설정합니다.
- `backend-env` Secret에 실제 `REC_FEATURE_REDIS_URL`, `KAFKA_BOOTSTRAP_SERVERS`, `CONVERSION_DATABASE_DSN`을 설정합니다. 추천 모델 묶음을 사용할 때는 `REC_BUNDLE_BUCKET`, `REC_CURRENT_KEY`, `REC_RELATION_DSN`을 함께 설정하고 객체 저장소 접근 권한을 제공합니다.
- FastAPI는 구매 전환 모델을 `conversion-models` PVC에서 읽습니다. 파드 안의 경로는 `/models/conversion`이며 읽기 전용입니다.

On-Premises에서는 모델 파일을 담은 공유 볼륨을 먼저 준비합니다. [PVC 매니페스트](../../srcs/kubernetes/onprem/conversion-models-pvc.yaml)는 `default` 네임스페이스에서 StorageClass가 없는 기존 PV `onprem-conversion-models`를 지정합니다. PV는 `ReadOnlyMany`와 64Mi 이상의 용량을 제공해야 합니다. 백엔드를 다른 네임스페이스에 배포할 때는 PVC의 `metadata.namespace`도 같은 값으로 맞춥니다.

`default`에 배포할 때는 `infra/`에서 다음 명령을 실행하고 PVC 상태가 `Bound`인지 확인합니다.

```sh
kubectl apply -f srcs/kubernetes/onprem/conversion-models-pvc.yaml
kubectl -n default get pvc conversion-models
```

`infra/`에서 `kubectl -n "$NS" apply -k srcs/kubernetes/backend/`를 실행합니다. `kubectl -n "$NS" rollout status deployment/backend`로 파드가 준비되었는지 확인합니다. 백엔드의 준비 검사는 TCP 8000 포트 연결을 확인합니다. 추천·모델 로딩 결과는 실제 쇼핑몰 요청으로 확인합니다.

[백엔드 HPA](../../srcs/kubernetes/backend/hpa.yaml)는 프론트와 같은 Metrics Server를 사용해 FastAPI 파드를 2~3개로 조절합니다. 평균 사용률 목표는 파드당 CPU 요청량 `1400m`의 60%인 `840m`입니다. 배포한 네임스페이스에서 `kubectl -n "$NS" get hpa backend -w`로 사용률과 복제 수를 확인합니다.

## 쇼핑몰 프론트 배포

`dev`의 `web/Dockerfile`로 빌드한 `seonghyeonjo2/final-project:web-v1`을 Django, 정적 파일 초기화 컨테이너, 장바구니 워커가 함께 사용합니다. [프론트 Deployment](../../srcs/kubernetes/frontend/deployment.yaml)

같은 네임스페이스에 `frontend-env` Secret을 준비합니다. Django 기동에는 `DJANGO_SECRET_KEY`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`가 필요합니다. `DJANGO_ALLOWED_HOSTS`에는 `localhost`와 서비스 호스트명, 외부 접속 호스트명을 쉼표로 구분해 넣습니다. 임시 터널 주소가 매번 바뀌는 시연에서는 `.trycloudflare.com`으로 해당 하위 도메인을 허용할 수 있습니다. 장바구니·행동 이벤트에 사용할 `REDIS_URL`, `KAFKA_BOOTSTRAP_SERVERS`를 지정합니다.

On-Premises에서는 Django와 장바구니 워커가 공유하는 `frontend-env`에 다음 세 값을 설정합니다.

```dotenv
POSTGRES_HOST=192.168.0.234,192.168.0.235,192.168.0.236
POSTGRES_PORT=5000
POSTGRES_TARGET_SESSION_ATTRS=read-write
```

새 DB 연결에서 첫 주소에 접속할 수 없으면 PostgreSQL 드라이버가 다음 주소를 시도합니다. 기존 배포의 Secret을 변경했다면 같은 네임스페이스에서 `kubectl -n "$NS" rollout restart deployment/frontend deployment/cart-worker`로 두 앱의 환경변수를 갱신합니다. 장애 전환 후에는 새 장바구니 쓰기가 성공하는지 확인합니다. 끊긴 연결에서 이미 실행 중이던 요청은 실패할 수 있습니다.

앱 릴리스마다 같은 이미지와 DB 설정으로 `python manage.py migrate --noinput`을 한 번 수행합니다. 이후 `infra/`에서 `kubectl -n "$NS" apply -k srcs/kubernetes/frontend/`로 적용합니다. Nginx 설정을 바꾼 뒤에는 `kubectl -n "$NS" rollout restart deployment/frontend`로 다시 읽힙니다.

[프론트 HPA](../../srcs/kubernetes/frontend/hpa.yaml)는 Metrics Server의 CPU 지표를 사용해 파드를 2~3개로 조절합니다. 평균 사용률 목표는 CPU 요청량(파드당 300m)의 60%입니다. 배포한 네임스페이스에서 `kubectl -n "$NS" get hpa frontend -w`로 측정값과 복제 수를 확인합니다.

## 장바구니 워커 배포

[장바구니 워커](../../srcs/kubernetes/cart-worker/deployment.yaml)는 프론트와 같은 Django 이미지와 `frontend-env` Secret을 사용합니다. DB 마이그레이션을 마친 뒤 프론트와 같은 네임스페이스에서 `infra/` 기준으로 `kubectl -n "$NS" apply -f srcs/kubernetes/cart-worker/`를 실행합니다. 워커는 PostgreSQL에 커밋된 장바구니 행동을 Redis에 반영하며 프론트 복제 수와 독립적으로 실행됩니다.

## 쇼핑몰 시연용 Quick Tunnel

[프론트 Service](../../srcs/kubernetes/frontend/service.yaml)를 먼저 만들고 같은 네임스페이스에 [Quick Tunnel Deployment](../../srcs/kubernetes/cloudflared/deployment.yaml)를 적용합니다. 터널 파드는 외부 DNS로 Cloudflare 주소를 조회하고, Kubernetes가 환경변수로 전달한 `frontend` Service의 IP와 포트로 쇼핑몰 요청을 보냅니다. Service는 요청을 프론트 파드의 Nginx 포트 `8080`으로 전달합니다. 터널은 복제본 1개의 독립 Deployment입니다. 프론트 HPA가 파드를 늘릴 때도 터널은 하나입니다.

```sh
kubectl -n "$NS" rollout status deployment/frontend
kubectl -n "$NS" apply -f srcs/kubernetes/cloudflared/deployment.yaml
kubectl -n "$NS" logs -f deployment/cloudflared
```

로그에 나온 임시 주소의 `/store/`에서 상품 목록이 열리는지 확인합니다. 터널이 새로 시작되면 현재 주소를 다시 확인합니다. 프론트 Service를 삭제하고 다시 만들어 ClusterIP가 바뀌었다면 `kubectl -n "$NS" rollout restart deployment/cloudflared`로 Service 환경변수를 갱신합니다.

프론트·백엔드 HPA의 CPU 사용률은 [Metrics Server 설치와 확인](monitoring.md#프론트백엔드-hpa-공용-metrics-server)을 참고합니다.

## Jenkins에서 Argo CD로 이미지 배포

Argo CD 설치 후 두 Application을 등록합니다. 각 Application의 첫 동기화 전 Argo CD Diff에서 시연 환경의 설정 차이를 확인합니다. 백엔드는 기존 추천 판정 ConfigMap과 모델 PVC를 사용합니다.

배포를 허용할 Jenkins 잡 환경에 ARGOCD_DEPLOY_ENABLED=true를 설정합니다. argocd-deploy-ssh에 배포 계정의 SSH 키를, argocd-deploy-known-hosts에 검증한 호스트 키를 Secret file로 등록합니다. 컨트롤 플레인의 배포 계정은 Argo CD CLI로 로그인해 있어야 하며 frontend와 backend Application을 조회, 갱신, 동기화할 권한이 필요합니다. Jenkins는 Docker Hub 게시가 성공하면 해당 Application의 태그를 변경하고 동기화합니다.
