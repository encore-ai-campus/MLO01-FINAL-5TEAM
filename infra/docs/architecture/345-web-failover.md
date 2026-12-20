# 워커 장애 시 추천 요청을 보호하기 위해 Envoy를 두 구간에 두는 이유

[인프라 이슈 #345](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/issues/345) · [워커 장애 시험 기록](../verification/worker-failover.md) · [기존 쇼핑몰 배포 절차](../kubernetes/serving.md)

**결정**　터널 파드와 프론트 파드에 Envoy를 하나씩 둔다. 터널 쪽은 정상 프론트를 고르고, 프론트 쪽은 정상 FastAPI를 고른다. 두 구간에서 파드별 HTTP 상태를 검사하고, 요청 경로와 메서드에 따라 재시도 조건을 구분한다.

**상태**　2026년 12월 18일 설계 결정. 비교 기준은 `infra;#345`의 `b41daba`다. Envoy 적용과 장애 재시험은 아직 진행하지 않았다. 사용자 요청이 **7초 안에 정상 추천을 받는 것**이 목표다.

## 장애 판단과 복구 목표

사용자 요청은 살아 있는 복제본이 7초 안에 처리한다. 별도로 워커 종료 요청부터 **다른 워커에서 프론트와 백엔드가 모두 기존 수만큼 Ready가 될 때까지 120초 이내**를 목표로 한다. 기존 워커를 다시 켜서 복구한 경우는 구분한다.

| 항목 | 설계값 | 선정 근거 |
| --- | --- | --- |
| Lease 갱신 / 노드 확인 | 약 5초 / 2초 | 기존 시험의 관측 주기를 유지한다. |
| 노드 장애 판단 | 마지막 신호 후 35초 | PC 3에서 관측한 약 30초의 저장장치 정지를 고려해 15초보다 여유를 둔다. 마지막 갱신 시점에 따라 일시 정지도 장애로 판단할 수 있다. |
| 프론트·백엔드 퇴거 대기 | 30초 | 일시 단절의 복귀를 기다리면서 기본 300초보다 빨리 복제본을 보충한다. 다른 워크로드는 유지한다. |
| 두 Deployment의 복제본 복구 | 120초 | 35초와 30초를 합친 약 65초 뒤 남는 약 55초를 스케줄링·이미지 준비·기동·준비 검사에 배정한 팀 목표다. 실제 시간은 신호와 taint 부여 시점에 따라 달라진다. |

[Syself의 퇴거 대기 사례](https://syself.com/support/why-do-pods-get-evicted-after-30-seconds-when-a-node-goes-unreachable)와 [Google Cloud의 상태 저장 앱 복구 목표](https://cloud.google.com/blog/products/containers-kubernetes/introducing-gke-stateful-high-availability-controller)는 참고 사례다. 우리 환경의 달성 여부는 [장애 재시험](../verification/worker-failover.md)에서 판정한다. [Redis 디스크 분리 기록](../vm/README.md)과 [노드 설정](../ansible/onprem.md)도 함께 참고한다.

## 터널에서 한 번만 우회하면 왜 부족한가

12월 18일에는 프론트 한 개와 FastAPI 한 개가 함께 있던 `k8s-04` VM을 정상 종료했다. 프론트는 `k8s-01`에, FastAPI는 `k8s-02`에 한 개씩 남았다. 내부 프론트 Service에 비로그인 추천 GET을 0.75초 간격으로 보냈다.

| 관측 구간 | 결과 |
| --- | --- |
| VM 종료 요청부터 노드가 Unknown으로 관측될 때까지 | 17.96초 |
| 종료 요청부터 Ready 복귀 전까지 시작한 295건 | HTTP 503 6건, 클라이언트 시간 초과 10건, 연결 거절 1건 |
| 503 응답 6건의 요청 ID 대조 | Django에서 추천 API 연결 거절 1건, 연결 시간 초과 5건 |

503을 돌려준 6건은 이미 프론트에 도착했다. 터널 쪽에서 정상 프론트를 고르더라도 Django가 다시 응답 없는 FastAPI에 연결하면 추천 요청이 실패할 수 있다. 그래서 **두 번째 연결을 시작하는 Django 옆에도 프록시를 둔다.** 503의 실제 목적지 IP와 나머지 11건의 실패 지점은 확인되지 않았다. 이 시험은 공개 터널을 거치지 않았으므로 터널의 장애 전환 시간은 별도로 측정한다.

## 처음 검토한 HAProxy와 Nginx 조합에서 바꾼 이유

초기안은 터널 옆 HAProxy가 프론트를 주기적으로 검사하고, 프론트의 기존 Nginx가 FastAPI 연결에 실패하면 다른 대상으로 재시도하는 방식이었다. 기존 구성 요소를 재사용할 수 있고 프론트마다 컨테이너가 추가되지 않는 장점이 있다.

최종안에서는 **요청이 드문 시간에도 두 구간 모두 장애를 미리 감지**하고, 장애가 발생하면 어느 구간에서 어느 파드를 제외하고 재시도했는지 같은 형식으로 추적하는 것을 우선했다. 기존 오픈소스 Nginx의 수동적 상태 검사는 실제 요청이 실패해야 오류를 누적한다. 양쪽에 HAProxy를 배치해도 능동 검사는 가능하다. Envoy를 선택한 이유는 DNS로 발견한 파드별 상태, 실제 요청 오류에 따른 대상 제외, 재시도 통계를 두 구간에서 같은 설정 체계로 관리할 수 있기 때문이다.

| 검토한 방법 | 이번 결정에서 고려한 점 |
| --- | --- |
| Kubernetes Service와 readiness 유지 | 기본 복구에 계속 사용한다. 노드 상태가 갱신되기 전에 시작한 HTTP 요청의 재시도는 호출 경로에서 처리한다. |
| Lease를 1초마다 갱신하는 별도 컨트롤러 | 현재 약 5초 간격에서 1초로 줄이면 노드 5대의 갱신이 분당 약 60회에서 300회로 늘어난다. 이는 Lease 요청만의 계산이다. 단일 컨트롤 플레인의 일시 지연을 장애로 오인할 수 있고, 노드가 살아 있는 동안 Django만 멈추는 경우를 잡지 못한다. |
| HAProxy와 기존 Nginx | 프론트 자원 부담이 작다. 초기안에서는 백엔드 장애를 첫 요청 전에 찾으려면 별도 능동 검사 수단이 필요하다. |
| 두 구간에 Envoy | 파드별 검사, 오류에 따른 제외, 재시도와 관측 방식을 통일한다. 대신 프론트 복제본이 늘 때마다 Envoy의 CPU·메모리와 상태 검사 요청도 증가한다. |
| Istio 또는 kube-proxy 직접 수정 | 이번 변경은 웹 요청 두 구간에 한정한다. 메시 제어 구성이나 클러스터 네트워크 구성 요소의 별도 빌드·업그레이드까지 관리할 필요가 없다. |

Envoy가 HAProxy보다 빠르거나 저렴하다는 실측 근거는 없다. 동일 부하에서 정상 응답 지연과 프록시 자원 사용량을 비교한 뒤 운영 여부를 판단한다.

## 바뀌는 요청 경로

```text
공개 요청
  → 터널 파드 [cloudflared → 로컬 Envoy]
  → 정상 프론트 파드 [Nginx :8080 → Django :8000 → 로컬 Envoy]
  → 정상 FastAPI 파드 :8000

Airflow · 구매 전환 예측 워커 → 기존 backend:80 → FastAPI 파드
```

Headless Service는 DNS로 후보 파드 IP를 알려 준다. 각 Envoy는 Strict DNS로 받은 IP를 개별 대상으로 관리하고 파드의 실제 수신 포트로 직접 연결한다.

| 대상 | 설계와 이유 |
| --- | --- |
| [터널](../../srcs/kubernetes/cloudflared/deployment.yaml) | 기존 `FRONTEND_SERVICE_HOST` 의존성을 제거하고 같은 파드의 Envoy로 전달한다. 현재 외부 DNS만 쓰는 `dnsPolicy: None`을 조정해 클러스터 Service 이름이 해석되는지 확인한다. |
| [frontend-headless](../../srcs/kubernetes/frontend/service-headless.yaml) | 기존 frontend ClusterIP를 유지하고 별도 Headless Service로 Nginx 파드 IP를 찾아 8080번 포트로 연결한다. |
| [Django](../../srcs/kubernetes/frontend/deployment.yaml) | `RECOMMENDATION_API_HOST`를 프론트 파드 안의 Envoy로 변경한다. 기존 Nginx와 Django가 사용하는 8080·8000과 다른 로컬 포트를 쓴다. |
| [FastAPI](../../srcs/kubernetes/backend/deployment.yaml) | `backend-headless`를 별도로 추가해 `app=backend` 파드의 8000번 포트를 조회한다. 모니터링용 `obs225-api`의 변경과 웹 트래픽 경로를 분리한다. |
| [기존 backend](../../srcs/kubernetes/backend/service.yaml) | [Airflow](../../srcs/kubernetes/airflow/components.yaml)와 구매 전환 예측 워커가 쓰는 ClusterIP와 80번 포트를 유지한다. 이 호출에는 프론트 Envoy의 재시도 정책이 적용되지 않는다. |

기존 Nginx의 정적 파일 제공과 Django 전달, PostgreSQL용 HAProxy의 주 서버 선택은 그대로 둔다. Redis 복구도 별도 절차를 따른다. 터널 파드 자체가 사라지면 같은 파드의 Envoy도 사라진다. 동일 공개 주소를 유지하려면 서로 다른 워커에 같은 터널의 커넥터를 배치하고 별도로 장애 전환을 검증해야 한다.

## 요청별 재시도 원칙

터널 Envoy는 `GET /api/recommendations/`에 한해 연결 수립에 실패하거나 3초 안에 응답이 시작되지 않으면 다른 정상 프론트로 한 번 더 보낸다. 응답 전송이 시작된 뒤에는 다시 보내지 않는다. [정상 상태 측정](../verification/worker-failover.md)에서 내부 프론트 조회 76건의 최댓값은 1.335초였다. 3초는 이 관측값보다 여유를 두면서 두 번의 시도를 6.8초 안에 마칠 수 있도록 정한 초기 시험값이다. 긴 재생과 동시 접속이 겹친 조건은 별도로 확인한다.

POST는 대상 서버와 연결되기 전에 실패한 경우에만 한 번 재시도한다. 서버가 주문을 저장한 뒤 응답만 유실되면 같은 주문이 두 번 들어갈 수 있다. 내부 추천 POST 두 경로도 시간 초과 예외를 두지 않는다.

다만 외부 GET을 다시 보내면 두 번째 Django가 새 내부 추천 POST를 만들 수 있다. 첫 요청의 추론이 계속되면 처리량과 로그가 늘 수 있으므로 외부 요청별 내부 호출 수도 확인한다. [구간별 설정과 미반영 항목](../kubernetes/serving.md)을 배포 전에 대조한다.

## 7초 목표를 검증하는 방법

1. **측정 조건을 맞춘다.** 프론트와 API를 각각 두 워커 이상에 분산하고 한 워커에 두 종류의 파드를 한 개씩 둔다. 기존 내부 추천 GET 시험을 재현하고, 공개 주소를 거친 시험은 별도로 기록한다. 정상 상태의 지연과 프록시 CPU·메모리도 측정한다.
2. **실제 앱까지 검사한다.** 프론트는 Nginx를 거쳐 Django가 답하는 경로를, 백엔드는 FastAPI의 요청 처리 준비 여부를 확인하는 경로를 쓴다. 초안의 검사 경로는 프론트 `/`와 백엔드 `/metrics`다. 모델 준비 여부는 실제 추천 결과로 따로 판정한다. 1초 간격, 연속 실패 3회, 연속 성공 2회는 시험 시작값이다. 실제 제외 시간은 검사 제한 시간과 실행 시점에 따라 달라진다.
3. **전체 응답 시간을 잰다.** 두 구간의 연결·대기·재시도와 사용자에게 응답을 전달하는 시간까지 7초에 포함한다. 프론트가 먼저 반환한 HTTP 503은 응답 시간 초과와 구분한다.
4. **워커 복귀 전에 판정한다.** 외부 요청 ID와 각 Django 시도에서 생성한 내부 요청 ID를 연결해 두 Envoy와 Django·FastAPI 로그를 대조한다. 파드별 제외·복귀 시각, 재시도 목적지, 전체 요청 수, 7초 이내 정상 추천 수, 대체 추천 수, 503·시간 초과·연결 실패 수를 남긴다. 첫 성공 한 건이나 HTTP 200만으로 통과 처리하지 않는다. 로그인·손님 세션의 개인화 상품과 새 행동의 예측 DB 저장은 따로 확인한다.

## 참고 자료

- [Kubernetes Headless Service](https://kubernetes.io/docs/concepts/services-networking/service/#headless-services) · [Envoy의 Strict DNS](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/service_discovery)
- [Envoy 능동 상태 검사](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/health_checking) · [비정상 대상 제외](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/outlier)
- [HAProxy 상태 검사](https://www.haproxy.com/documentation/haproxy-configuration-tutorials/reliability/health-checks/) · [NGINX 상태 검사](https://docs.nginx.com/nginx/admin-guide/load-balancer/http-health-check/)
- [Lyft가 서비스 간 통신에 Envoy를 도입한 배경](https://eng.lyft.com/announcing-envoy-c-l7-proxy-and-communication-bus-92520b6c8191)
