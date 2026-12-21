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

FastAPI는 `web/recommendation_api`에서 빌드한 API 이미지를 사용합니다. [백엔드 Deployment](../../srcs/kubernetes/backend/deployment.yaml)

프론트와 같은 네임스페이스에 다음 입력을 준비합니다.

- `recommendation-token` Secret의 `recommendation_token` 키에 비어 있지 않은 ASCII 토큰을 저장합니다. Django와 FastAPI는 같은 파일을 읽습니다. Django의 연결 주소는 프론트 Kustomize 설정의 `frontend-runtime`에서 관리합니다. Envoy 구성은 `127.0.0.1:8081`을 사용합니다.
- `backend-env` Secret에 실제 `REC_FEATURE_REDIS_URL`, `KAFKA_BOOTSTRAP_SERVERS`, `CONVERSION_DATABASE_DSN`을 설정합니다. 추천 모델 묶음을 사용할 때는 `REC_BUNDLE_BUCKET`, `REC_CURRENT_KEY`, `REC_RELATION_DSN`을 함께 설정하고 객체 저장소 접근 권한을 제공합니다.
- 구매 전환 모델은 RustFS의 current.json을 통해 불러옵니다. [백엔드 Kustomize 설정](../../srcs/kubernetes/backend/kustomization.yaml)에서 버킷, 객체 키, 엔드포인트, 갱신 주기와 기존 추천 모델용 판정 정보를 관리합니다. 기존 conversion-models PVC의 유지 여부는 별도로 판단합니다.

[설정 검사](../../srcs/kubernetes/ci-cd/config/README.md)를 거친 뒤 수동 설치 시에는 `infra/`에서 `kubectl -n "$NS" apply -k srcs/kubernetes/backend/`를 사용합니다. `kubectl -n "$NS" rollout status deployment/backend`로 준비 상태를 확인합니다. 준비 검사는 HTTP `/metrics`를 사용합니다. 추천과 모델 로딩 결과는 실제 요청으로 별도 확인합니다.

[백엔드 HPA](../../srcs/kubernetes/backend/hpa.yaml)는 프론트와 같은 Metrics Server를 사용해 FastAPI 파드를 2~3개로 조절합니다. 평균 사용률 목표는 파드당 CPU 요청량 `500m`의 60%인 `300m`입니다. 메모리 요청량은 파드당 `1Gi`입니다. 배포한 네임스페이스에서 `kubectl -n "$NS" get hpa backend -w`로 사용률과 복제 수를 확인합니다.

## 쇼핑몰 프론트 배포

`web/Dockerfile`로 빌드한 이미지를 Django와 정적 파일 초기화 컨테이너에서 함께 사용합니다. 장바구니 워커는 별도 Deployment에서 버전을 지정합니다. [프론트 Deployment](../../srcs/kubernetes/frontend/deployment.yaml)

같은 네임스페이스에 `frontend-env` Secret을 준비합니다. Django 기동에는 `DJANGO_SECRET_KEY`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`가 필요합니다. `DJANGO_ALLOWED_HOSTS`에는 `localhost`와 서비스 호스트명, 외부 접속 호스트명을 쉼표로 구분해 넣습니다. 임시 터널 주소가 매번 바뀌는 시연에서는 `.trycloudflare.com`으로 해당 하위 도메인을 허용할 수 있습니다. 장바구니·행동 이벤트에 사용할 `REDIS_URL`, `KAFKA_BOOTSTRAP_SERVERS`를 지정합니다.

On-Premises에서는 Django와 장바구니 워커가 공유하는 `frontend-env`에 다음 세 값을 설정합니다.

```dotenv
POSTGRES_HOST=192.168.0.234,192.168.0.235,192.168.0.236
POSTGRES_PORT=5000
POSTGRES_TARGET_SESSION_ATTRS=read-write
```

새 DB 연결에서 첫 주소에 접속할 수 없으면 PostgreSQL 드라이버가 다음 주소를 시도합니다. 기존 배포의 Secret을 변경했다면 같은 네임스페이스에서 `kubectl -n "$NS" rollout restart deployment/frontend deployment/cart-worker`로 두 앱의 환경변수를 갱신합니다. 장애 전환 후에는 새 장바구니 쓰기가 성공하는지 확인합니다. 끊긴 연결에서 이미 실행 중이던 요청은 실패할 수 있습니다.

앱 릴리스마다 같은 이미지와 DB 설정으로 `python manage.py migrate --noinput`을 한 번 수행합니다. 이후 `infra/`에서 `kubectl -n "$NS" apply -k srcs/kubernetes/frontend/`로 적용합니다. [프론트 Kustomize 설정](../../srcs/kubernetes/frontend/kustomization.yaml)의 화면 행동 모드와 압축 형식은 생성된 ConfigMap을 통해 전달됩니다. Nginx 설정을 바꾼 뒤에는 `kubectl -n "$NS" rollout restart deployment/frontend`로 다시 읽힙니다.

[프론트 HPA](../../srcs/kubernetes/frontend/hpa.yaml)는 Metrics Server의 CPU 지표를 사용해 파드를 2~3개로 조절합니다. 평균 사용률 목표는 파드당 CPU 요청량 `300m`의 60%인 `180m`입니다. CPU와 메모리 요청량은 Nginx `50m/32Mi`, Django `150m/256Mi`, Envoy `100m/64Mi`입니다. 배포한 네임스페이스에서 `kubectl -n "$NS" get hpa frontend -w`로 측정값과 복제 수를 확인합니다.

## 홈 추천 10번째 자리 탐색과 일 배치 인기 목록

프론트(Django·`copy-static`)와 백엔드(FastAPI)는 #361·#362·#363을 포함한 `94cecde`의 게시 이미지를 digest로 고정한다. 기본 배포 설정은 양쪽의 `REC_HOME_EXPLORATION_ENABLED=1`과 프론트의 `SCREEN_BEHAVIOR_SCOPE=auto`다. 프론트와 백엔드의 Kustomize `configMapGenerator.literals`에서 환경별 값을 관리한다.

| 적용 대상 | 설정 |
| --- | --- |
| Django | 탐색 연동 검증을 할 재생 환경에서 `SCREEN_BEHAVIOR_SCOPE=auto`, `REC_HOME_EXPLORATION_ENABLED=1`을 설정한다. `REDIS_URL`은 해당 실행의 `rec:clock:current`를 가진 Redis DB 0을 가리킨다. |
| FastAPI | Django 전체가 새 설정으로 Ready가 된 뒤 `REC_HOME_EXPLORATION_ENABLED=1`을 설정한다. `REC_FEATURE_REDIS_URL`이 같은 재생 DB 0을 읽을 수 있어야 한다. |
| FastAPI의 재생 없이 시작하는 환경 | 백엔드 기본값은 `REC_FALLBACK_LIVE_RUN_ID=nov-full-20261212`다. 게시를 확인한 실행 ID로 관리한다. 재생 중에는 요청의 재생 실행 ID로 명세를 조회한다. |

탐색 플래그, 행동 범위와 게시 실행 ID는 runtime ConfigMap을 통해 `envFrom`으로 받는다. 기존 Deployment나 Argo CD에 직접 지정한 `env`가 남아 있으면 그 값이 우선한다. 전환 전 직접 지정값과 ConfigMap의 일치 여부 및 기존 파드가 참조하는 ConfigMap의 존재를 확인한다.

배포 승인 후 두 앱에 새 이미지가 반영됐는지 확인한다. #363에서 로그인 쿠키 이름이 바뀌므로 프론트 롤링 교체 중 구버전·신버전이 섞이는 시간을 고려해 점검 시간을 잡는다. 탐색을 활성화할 때는 먼저 Django 전 복제본의 롤아웃과 설정을 확인하고 FastAPI에서 마지막으로 켠다. 탐색을 끌 때는 FastAPI에서 먼저 끄고 Django 설정을 되돌린다. Argo CD 관리 환경에서는 승인된 Git 변경과 동기화 순서로 각 단계를 진행한다.

1. 형식 3 수신과 `bronze_feedback`의 `is_exploration` 열, 60초 집계기가 준비됐는지 확인한다. Redis DB 0의 `rec:bandit:exploration:{run}:{model}`이 해당 재생 실행과 서빙 모델의 10번째 위치에 해당하는지 확인한다. 유효한 빈 집계도 쓸 수 있으며, 적격 후보는 11개 이상이어야 한다. [집계 계약과 대조 도구](../../../data-pipeline/docs/EXPLORATION.md)
2. 재생 시각이 진행 중인 상태에서 실제로 추첨된 10번째 카드를 한 번 노출하고 클릭한다. Kafka에서 두 이벤트가 형식 3이고 `is_exploration=true`인지, 클릭의 `impression_id`가 노출의 `log_id`와 일치하는지 확인한다. 일반 카드는 형식 2를 유지하는지 확인한다. Redis의 상품별 `[고유 노출 수, 클릭된 고유 노출 수]`가 노출 처리 후 `[+1, 0]`, 클릭 처리 후 누계 `[+1, +1]`인지 60초 갱신 경계 전후로 대조한다. 재생이 일시정지됐다면 재생 시각이 진행된 뒤 판정한다.
3. 인기 목록은 Redis DB 0의 `rec:day-close:{run_id}:manifest`에서 실행 ID·게시 목록 버전·기준 시각을 확인한다. 추천 API가 쓰는 RustFS 추천 모델 버킷에서 명세가 가리키는 `popular.json`과 체크섬을 읽을 수 있어야 한다. 게시 후 실제 대체 추천 요청을 보내 HTTP 200과 상품 순서를 확인하고, FastAPI의 `fallback_publication_loaded` 로그에 나온 실행 ID·목록 버전·기준 시각을 Redis 명세와 대조한다. 기본 갱신 주기는 60초다.
4. #363 회귀는 남아 있는 구버전 프론트가 없는 상태에서 확인한다. 로그인 만료 뒤 같은 브라우저의 익명 개인화와 클릭이 이어지고, 기존 탭의 행동 요청이 새 로그인으로 귀속되지 않는지 확인한다.

[홈 탐색 및 발행](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/pull/361) · [인기 목록 게시 연동](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/pull/362) · [로그인 만료 처리](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/pull/363)

## 장바구니 워커 배포

[장바구니 워커](../../srcs/kubernetes/cart-worker/deployment.yaml)는 Django 이미지와 `frontend-env` Secret을 사용합니다. DB 마이그레이션을 마친 뒤 프론트와 같은 네임스페이스에서 `infra/` 기준으로 `kubectl -n "$NS" apply -f srcs/kubernetes/cart-worker/`를 실행합니다. 워커는 PostgreSQL에 커밋된 장바구니 행동을 Redis에 반영하며 프론트 복제 수와 독립적으로 실행됩니다.

## 워커 장애 대응 배포 계획 (#345)

[설계](../architecture/345-web-failover.md) 기준이며 배포와 [재시험](../verification/worker-failover.md)은 아직 남아 있습니다. 기존 frontend·backend ClusterIP를 유지합니다. Airflow와 예측 워커는 기존 backend를 사용합니다.

1. 배포 전 세 구성의 기존 리비전과 복제본 수를 기록합니다. 프론트와 백엔드가 각각 서로 다른 워커에 있고 남은 워커에 대체 파드를 띄울 자원이 있는지 확인합니다.
2. 두 Deployment에 `node.kubernetes.io/not-ready`와 `node.kubernetes.io/unreachable` 각각의 `NoExecute` toleration이 `tolerationSeconds: 30`으로 반영됐는지 확인합니다. 다른 파드의 퇴거 대기는 유지합니다.
3. `infra/`에서 각 디렉터리를 `kubectl kustomize srcs/kubernetes/<디렉터리>`로 렌더링합니다. Envoy DNS 이름은 default 네임스페이스를 사용하므로 대상과 일치해야 합니다. 승인 후 backend → frontend → cloudflared 순으로 단계별 적용하고 Ready와 실제 추천 응답을 확인합니다. Envoy 설정을 포함하려면 각 디렉터리에 `apply -k`를 사용합니다.
4. [터널 Envoy](../../srcs/kubernetes/cloudflared/config/envoy.yaml)는 로컬 8080에서 frontend-headless의 8080으로, [프론트 Envoy](../../srcs/kubernetes/frontend/config/envoy.yaml)는 로컬 8081에서 backend-headless의 8000으로 전달합니다. 두 구간 모두 1초 간격으로 검사하고 연속 실패 3회에 제외, 성공 2회에 복귀시킵니다.
5. 아래 재시도 정책과 렌더링한 설정을 대조합니다. 재전송이 허용되는 상황과 금지되는 상황을 각각 시험합니다.
6. 문제가 생기면 이전 리비전의 터널 → 프론트 → 백엔드 순으로 설정과 Deployment를 함께 복원합니다. 기존 Service로 연결되는지, 공개 주소와 추천 응답이 정상인지 확인합니다.

### Envoy 구간별 재시도 정책

두 구간의 연결 제한은 1초입니다. 각 경로에서 최초 시도 외에 다른 정상 파드로 최대 한 번만 재시도합니다.

| 호출 경로 | 연결 수립 전 실패 | 연결 후 응답 시간 초과 | 경로 전체 제한 |
| --- | --- | --- | --- |
| 터널 → 프론트 `GET /api/recommendations/` | 재시도 | 시도당 3초 동안 응답이 시작되지 않으면 재시도 | 6.8초 |
| 터널 → 프론트 주문·장바구니·로그인 POST | 재시도 | 재전송 금지 | 추천 GET 제한을 적용하지 않음 |
| Django → FastAPI `POST /internal/recommendations`, `POST /internal/recommendations/detail` | 재시도 | 재전송 금지 | 5초 |

**배포 전 확인 사항** — 추천 GET에만 `per_try_timeout: 3s`를 설정합니다. 터널의 POST 연결 실패 재시도는 `/store/login/`, `/api/cart/{add,update,remove,clear}/`, `/api/behavior/{cart,purchase}/`에 한정합니다. 내부 추천 POST 두 경로도 `connect-failure`만 허용합니다. 그 밖의 경로에는 일괄 재시도를 추가하지 않습니다. 기존 backend Service를 직접 호출하는 Airflow와 구매 전환 예측 워커는 이 정책을 거치지 않습니다.

외부 6.8초에는 내부 호출 시간도 포함됩니다. HTTP 503 응답은 이 정책의 재시도 대상이 아닙니다. [설계 근거](../architecture/345-web-failover.md)와 [시험 절차](../verification/worker-failover.md)를 참고합니다.

## 쇼핑몰 시연용 Quick Tunnel

아래 절차는 Envoy 도입 전 리비전에 해당합니다. Envoy 구성은 위 배포 계획을 따릅니다.

[프론트 Service](../../srcs/kubernetes/frontend/service.yaml)를 먼저 만들고 같은 네임스페이스에 [Quick Tunnel Deployment](../../srcs/kubernetes/cloudflared/deployment.yaml)를 적용합니다. 터널 파드는 외부 DNS로 Cloudflare 주소를 조회하고, Kubernetes가 환경변수로 전달한 `frontend` Service의 IP와 포트로 쇼핑몰 요청을 보냅니다. Service는 요청을 프론트 파드의 Nginx 포트 `8080`으로 전달합니다. 터널은 복제본 1개의 독립 Deployment입니다. 프론트 HPA가 파드를 늘릴 때도 터널은 하나입니다.

```sh
kubectl -n "$NS" rollout status deployment/frontend
kubectl -n "$NS" apply -f srcs/kubernetes/cloudflared/deployment.yaml
kubectl -n "$NS" logs -f deployment/cloudflared
```

로그에 나온 임시 주소의 `/store/`에서 상품 목록이 열리는지 확인합니다. 터널이 새로 시작되면 현재 주소를 다시 확인합니다. 프론트 Service를 삭제하고 다시 만들어 ClusterIP가 바뀌었다면 `kubectl -n "$NS" rollout restart deployment/cloudflared`로 Service 환경변수를 갱신합니다.

프론트·백엔드 HPA의 CPU 사용률은 [Metrics Server 설치와 확인](monitoring.md#프론트백엔드-hpa-공용-metrics-server)을 참고합니다.
