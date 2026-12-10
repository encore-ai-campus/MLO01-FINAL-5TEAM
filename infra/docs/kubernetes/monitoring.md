# HPA와 워커 모니터링

Metrics Server는 프론트·백엔드 HPA에 현재 CPU 지표를 제공합니다. 시험 중 CPU·메모리 이력은 Prometheus가 수집하고 Grafana에서 조회합니다. 모니터링 구성은 `kube-system`에 배포합니다. 아래 경로는 `infra/` 기준이며, `NS`는 프론트·백엔드의 네임스페이스입니다.

## 프론트·백엔드 HPA 공용 Metrics Server

`infra/`에서 클러스터당 한 번 적용합니다. [Metrics Server v0.9.1 공식 배포본](https://github.com/kubernetes-sigs/metrics-server/releases/tag/v0.9.1)을 사용하며, kubelet 서버 인증서는 클러스터 CA로 검증합니다. kubeadm 기본 자체 서명 인증서를 쓰는 노드는 먼저 클러스터 CA가 서명하고 해당 노드 InternalIP가 SAN에 포함된 kubelet 서버 인증서를 준비합니다. kubeadm의 `serverTLSBootstrap` 방식을 사용할 경우 노드 신원과 요청 주소를 확인한 뒤 kubelet-serving CSR을 승인합니다.

```sh
kubectl apply -f srcs/kubernetes/metrics-server/components.yaml
kubectl wait --for=condition=Available apiservice/v1beta1.metrics.k8s.io --timeout=120s
kubectl -n "$NS" top pods
kubectl -n "$NS" get hpa frontend backend -w
```

Metrics Server는 kubelet에서 컨테이너의 최근 CPU·메모리를 조회합니다. 현재 CPU 기준으로 자동 확장하는 대상은 `frontend`와 `backend`입니다. 실제 CPU 값이 두 HPA의 `TARGETS`에 표시되는지 확인합니다.

## 워커 파드 사용량 기록

[Prometheus](../../srcs/kubernetes/prometheus/components.yaml)는 워커를 자동으로 찾아 각 kubelet의 HTTPS `/metrics/resource`에서 15초마다 CPU·메모리 지표를 읽습니다. 예를 들어 첫 워커의 기본 주소는 `https://192.168.0.229:10250/metrics/resource`입니다. 각 워커의 kubelet 인증서는 클러스터 CA로 검증하며 인증서 SAN에 해당 내부 IP가 있어야 합니다. 데이터 PVC는 기본 StorageClass 또는 호환되는 5Gi 이상 PV가 필요합니다. AWS에서 gp3를 사용할 때는 gp3 StorageClass를 기본으로 지정하거나 PVC에 해당 이름을 지정합니다.

`infra/`에서 `kubectl apply -f srcs/kubernetes/prometheus/`로 배포합니다. `kubectl -n kube-system get pvc prometheus-data`에서 Bound를 확인하고, `kubectl -n kube-system port-forward svc/prometheus 9090:9090`으로 조회합니다. 수집 설정을 수정한 뒤에는 `kubectl -n kube-system rollout restart deployment/prometheus`로 반영합니다.

이 폴더를 적용하면 kube-state-metrics도 기동합니다. Kubernetes API에서 파드의 이름·단계·앱 라벨을 조회합니다. Prometheus가 네임스페이스와 파드 이름으로 kubelet 사용량에 이 정보를 연결합니다. 요청량은 CPU `50m`, 메모리 `64Mi`입니다.

Prometheus에서 아래 식을 조회합니다. 현재 구성에서 첫 식은 정상 수집된 워커 4대를 보여야 합니다.

```promql
sum(up{job="worker-resource"})
sum by (namespace, pod) (rate(container_cpu_usage_seconds_total{job="worker-resource",pod!=""}[2m]))
sum by (namespace, pod) (container_memory_working_set_bytes{job="worker-resource",pod!=""}) / 1024^2
```

이 수집 경로는 HPA 설정과 관계없이 해당 워커의 Spark·Airflow 등 컨테이너에도 적용됩니다. Prometheus의 TSDB 블록 보관 크기는 `4GB`, PVC 요청량은 `5Gi`입니다. 두 번째 식의 단위는 CPU 코어, 세 번째 식의 단위는 MiB입니다. 클러스터 내부 조회 주소는 `http://prometheus.kube-system.svc:9090`입니다.

## 워커별 프로세스 CPU·메모리

[Process Exporter](../../srcs/kubernetes/process-exporter/components.yaml)는 Linux 워커 `k8s-01`~`k8s-04`에 DaemonSet 파드를 하나씩 배치합니다. 각 파드는 워커의 `/proc`를 읽기 전용으로 열고, 등록된 그룹의 CPU·상주 메모리(RSS)·프로세스 수를 제공합니다. Grafana 본체는 `grafana`, 별도 실행 파일을 사용하는 Grafana 백엔드 플러그인은 `grafana-plugin` 그룹입니다. 수집하는 프로세스가 있는 워커에서 해당 그룹의 지표를 볼 수 있습니다.

`infra/`에서 아래 명령으로 배포합니다. Prometheus가 이미 실행 중이면 새 수집 설정을 읽도록 재시작합니다.

```sh
kubectl apply -f srcs/kubernetes/process-exporter/
kubectl apply -f srcs/kubernetes/prometheus/
kubectl -n kube-system rollout restart deployment/prometheus
kubectl -n kube-system rollout status daemonset/process-exporter
kubectl -n kube-system get pods -l app=process-exporter -o wide
```

마지막 명령에서 워커별로 파드 하나가 `Ready`인지 확인합니다. Prometheus 또는 Grafana Explore에서 첫 식은 `node`가 다른 네 대상에 대해 각각 `1`이어야 합니다. 두 번째 식은 프로세스 그룹별 사용 CPU 코어, 세 번째 식은 RSS 합계(MiB)입니다.

```promql
up{job="worker-process"}
sum by (node, groupname) (rate(namedprocess_namegroup_cpu_seconds_total{job="worker-process"}[2m]))
namedprocess_namegroup_memory_bytes{job="worker-process",memtype="resident"} / 1024^2
```

## Grafana에서 시험 지표 조회

[Grafana](../../srcs/kubernetes/grafana/components.yaml)는 `kube-system`에서 별도 파드로 실행하며, 시작할 때 위 Prometheus Service를 기본 데이터 소스로 등록합니다. 대시보드와 사용자 설정을 보관하는 `grafana-data` PVC의 초기 요청량은 1Gi입니다. 기본 StorageClass 또는 바인딩 가능한 PV를 준비합니다.

처음 설치할 때 관리자 암호가 든 로컬 파일을 준비하고 아래 첫 명령의 경로를 실제 파일 경로로 바꿉니다. `infra/`에서 실행합니다.

```sh
kubectl -n kube-system create secret generic grafana-admin --from-file=admin-password=/path/to/password-file
kubectl apply -k srcs/kubernetes/grafana/
kubectl -n kube-system rollout status deployment/grafana
kubectl -n kube-system port-forward svc/grafana 3000:3000
```

브라우저에서 `http://localhost:3000`을 열고 Grafana 계정으로 로그인합니다. **인프라 한눈에 보기 → On-Premises → PostgreSQL 또는 Kafka**에서 서버별 상태·CPU·메모리 카드를 확인합니다. 카드의 값을 누르면 해당 서버의 사용률 그래프로 이동합니다. VM 사용률은 40% 미만 초록, 40~60% 미만 노랑, 60% 이상 빨강으로 표시합니다.

**On-Premises** 화면의 **쇼핑몰**, **모니터링**, **클러스터 기반** 카드는 각각 그룹의 파드 수와 CPU·메모리 합계를 표시합니다. 그룹 카드의 값을 누르면 그 그룹에 속한 앱 라벨 카드가 열립니다. 앱 카드에서 파드 목록으로 들어간 뒤 네임스페이스와 파드를 선택해 컨테이너별 사용량을 확인할 수 있습니다.

그룹은 `app.kubernetes.io/name`이나 `app` 라벨로 지정합니다. 둘 다 비어 있는 파드는 **미분류 파드**로, 다른 라벨은 **전체 앱 라벨**에서도 확인할 수 있습니다. **AWS** 화면은 `aws-vm` 수집 작업에서 `host` 라벨이 붙은 EC2를 표시합니다. 현재 On-Premises 설정에서 AWS 수집 대상은 비어 있습니다.

Grafana는 ConfigMap으로 읽기 전용 마운트한 JSON을 파일로 프로비저닝합니다. JSON을 바꾼 뒤 같은 `kubectl apply -k` 명령으로 반영합니다. 화면은 10초마다 새로고침하고 Prometheus는 15초마다 수집합니다. [대시보드 JSON](../../srcs/kubernetes/grafana/dashboards/)

**PostgreSQL**, **Kafka**, **Redis**, **Kubernetes 노드** 카드에서 On-Premises VM 12대의 전체 CPU·메모리를 확인할 수 있습니다. Prometheus가 각 VM의 내부 IP와 TCP `9100`으로 접근할 수 있어야 합니다. Ubuntu VM에서는 기존 Node Exporter를 사용하거나 `prometheus-node-exporter` 패키지를 설치해 실행합니다. Prometheus의 **Targets**에서 `onprem-vm` 대상 12대를 확인합니다. 수집이 끊긴 VM은 그룹 평균에서 빠지고 상세에 수집 실패가 표시됩니다. VM 전체 사용량은 쇼핑몰 등 앱 카드에 표시되는 파드 사용량과 집계 범위가 다릅니다.

운영 중인 VM 12대에는 부팅 시 시작하는 `team5-node-exporter.service`를 적용했습니다. 각 VM에서 `systemctl is-enabled team5-node-exporter`와 `systemctl is-active team5-node-exporter`로 자동 시작과 실행 상태를 확인합니다. 컨트롤 플레인의 `team5-grafana-port-forward.service`는 Kubernetes에서 Grafana가 다시 준비되면 내부망 주소의 연결을 재시도합니다. [내부망 Grafana](http://192.168.0.228:3000/d/team5-infra-onprem)

Kubernetes 데이터는 **Explore → Prometheus**에서 `up{job="worker-resource"}`로 워커 수집 상태를, `up{job="pod-metadata"}`로 파드 메타데이터 수집 상태를 확인합니다. VM 카드와 그래프의 CPU는 최근 5분 평균 사용률입니다. Kubernetes의 파드·컨테이너 CPU는 최근 2분 평균을 코어 단위로 표시합니다.

## Discord 이벤트 알림

`K8s 운영`은 컨테이너 오류와 종료 사유, HPA 목표 복제 수 변경을 Discord에 보냅니다. 파드 오류 메시지에는 워크로드 이름, 대상 파드와 `kubectl describe pod` 명령이 포함됩니다. 파드 생성·삭제는 Kubernetes 이벤트에서 확인합니다. `default` 네임스페이스의 `cloudflared` 로그에서 Quick Tunnel 주소가 바뀌면 `/store/`의 정상 응답을 확인한 뒤 새 주소를 알립니다. 관측한 이벤트와 전송 대기 메시지는 `team5-discord-notifier-state` ConfigMap에 기록합니다.

예측 요청 처리 경보의 Discord 제목과 본문은 [운영 Alertmanager 설정](../../srcs/kubernetes/prometheus/alertmanager-discord.yaml)에 있습니다. 기존 Alertmanager가 설치된 클러스터에서 이 ConfigMap을 적용하고, 설정 파일이 갱신되면 Alertmanager의 설정을 다시 읽습니다. 알림 규칙과 수신 주소는 각각 Prometheus 및 기존 Secret에서 관리합니다.

운영 웹훅 주소는 관리자가 접근할 수 있는 로컬 파일로 준비합니다. `infra/`에서 실행합니다.

```sh
kubectl -n kube-system create secret generic team5-discord-webhook --from-file=url=/path/to/webhook-file
kubectl apply -k srcs/kubernetes/discord-notifier/
kubectl -n kube-system logs deployment/team5-discord-notifier
```

Discord 웹훅은 외부 HTTPS 연결을 사용합니다. 이 배포는 이벤트와 터널 주소를 보내며, CPU·메모리 임계값 경보는 Grafana Alerting에서 별도로 관리합니다.
