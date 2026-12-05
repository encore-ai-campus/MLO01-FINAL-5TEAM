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
kubectl apply -f srcs/kubernetes/grafana/
kubectl -n kube-system rollout status deployment/grafana
kubectl -n kube-system port-forward svc/grafana 3000:3000
```

브라우저에서 `http://localhost:3000`을 열고 `admin`으로 로그인합니다. **Explore → Prometheus**에서 `up{job="worker-resource"}`를 실행하면 정상 수집 중인 워커마다 1이 표시됩니다. 위의 CPU·메모리 식도 같은 화면에서 조회할 수 있습니다.
