# 쇼핑몰 모니터링 운영 가이드

아래 명령은 저장소의 `infra/`에서 실행합니다. Metrics Server는 HPA에 현재 CPU를 제공하고 Prometheus는 측정 이력을 저장합니다. Grafana는 이 지표와 별도 집계 자료를 보여 줍니다. Discord 알림은 Alertmanager와 Kubernetes 이벤트 알림기가 처리합니다.

## 먼저 확인할 항목

아래 조회는 배포와 알림 시험을 시작하지 않습니다. 현재 컨텍스트가 대상 클러스터인지 먼저 확인합니다.

```sh
NS=default
kubectl config current-context
kubectl -n kube-system get deploy prometheus grafana obs273-alertmanager team5-discord-notifier
kubectl -n "$NS" get deploy obs273-redis-lag purchase-exporter data-alerts
kubectl -n "$NS" get pvc delta-state
kubectl -n kube-system get pvc prometheus-data grafana-data
```

| 확인할 내용 | 먼저 볼 곳 | 판단 기준 |
|---|---|---|
| 지표가 비어 있음 | Prometheus의 Targets와 해당 Service의 EndpointSlice | 대상 누락, 수집 실패, 관측 구간에 요청이 없었던 경우를 나눠 본다. 미수집을 0으로 바꾸지 않는다. |
| 파드가 실패로 표시됨 | Grafana에서 노드 → 실행 중인 파드 → 파드 이름 | 실패·완료 이력은 현재 파드 목록과 분리한다. 현재 서비스 장애 여부는 해당 Deployment의 Ready 수로 확인한다. |
| 추천 적중률이나 클릭률이 그대로임 | [추천 성능 대시보드](../../srcs/kubernetes/grafana/dashboards/recommendation.json) | #244에서 받은 고정 집계다. 시간 선택으로 갱신되지 않는다. |
| 구매 경보가 없음 | Prometheus의 `purchase-performance`와 Rules → `PurchaseQualityDrop` | 수집 성공, 4개 지표, 평가 시각, 표본 및 경보 지속 조건을 순서대로 확인한다. |
| 품질·드리프트 알림이 없음 | `default/data-alerts` 로그 → Alertmanager → `discord-bridge` 로그 | 평가 입력이 게시됐는지 먼저 확인한다. 이 경로는 Prometheus 수집 작업에 포함되지 않는다. |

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

처음 설치할 때는 아래 배포 전 확인을 마친 후 승인된 범위에서 `kubectl apply -k srcs/kubernetes/prometheus/`를 사용합니다. 같은 디렉터리에 Alertmanager와 평가기까지 들어 있으므로 설정 하나를 갱신할 때는 변경 대상을 따로 확인합니다. `kubectl -n kube-system get pvc prometheus-data`에서 Bound를 확인하고 `kubectl -n kube-system port-forward svc/prometheus 9090:9090`으로 연결합니다. 브라우저에서 [수집 대상](http://localhost:9090/targets), [규칙](http://localhost:9090/rules), [Alertmanager 연결](http://localhost:9090/api/v1/alertmanagers)을 확인합니다.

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

Process Exporter 최초 설치 명령입니다. 기존 Prometheus에서는 먼저 `worker-process` 수집 작업이 있는지 확인합니다.

```sh
kubectl apply -f srcs/kubernetes/process-exporter/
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

브라우저에서 `http://localhost:3000`을 열고 Grafana 계정으로 로그인합니다. **쇼핑몰 운영 현황 → On-Premises → PostgreSQL 또는 Kafka**에서 서버별 상태·CPU·메모리 카드를 확인합니다. 카드의 값을 누르면 해당 서버의 사용률 그래프로 이동합니다. VM 사용률은 40% 미만 초록, 40~60% 미만 노랑, 60% 이상 빨강으로 표시합니다.

**On-Premises** 화면의 **쇼핑몰**, **모니터링**, **클러스터 기반** 카드는 각각 그룹의 파드 수와 CPU·메모리 합계를 표시합니다. 그룹 카드의 값을 누르면 그 그룹에 속한 앱 라벨 카드가 열립니다. 앱 카드에서 파드 목록으로 들어간 뒤 네임스페이스와 파드를 선택해 컨테이너별 사용량을 확인할 수 있습니다.

그룹은 `app.kubernetes.io/name`이나 `app` 라벨로 지정합니다. 둘 다 비어 있는 파드는 **미분류 파드**로, 다른 라벨은 **전체 앱 라벨**에서도 확인할 수 있습니다. **AWS** 화면은 `aws-vm` 수집 작업에서 `host` 라벨이 붙은 EC2를 표시합니다. 현재 On-Premises 설정에서 AWS 수집 대상은 비어 있습니다.

Grafana는 `/etc/grafana/dashboards`에 마운트한 [대시보드 JSON](../../srcs/kubernetes/grafana/dashboards/)을 10초마다 확인합니다. 현재 마운트된 ConfigMap의 내용만 바뀌면 볼륨 전파 후 갱신됩니다. Kustomize로 다시 생성하면 이름에 붙는 해시가 바뀌어 Grafana 파드가 교체될 수 있습니다. 변경 전 UID별 JSON과 현재 ConfigMap을 보관하고, 변경 후 같은 UID의 화면과 상세 링크를 확인합니다. Prometheus 수집 주기는 15초입니다.

**PostgreSQL**, **Kafka**, **Redis**, **Kubernetes 노드** 카드에서 On-Premises VM 12대의 전체 CPU·메모리를 확인할 수 있습니다. Prometheus가 각 VM의 내부 IP와 TCP `9100`으로 접근할 수 있어야 합니다. Ubuntu VM에서는 기존 Node Exporter를 사용하거나 `prometheus-node-exporter` 패키지를 설치해 실행합니다. Prometheus의 **Targets**에서 `onprem-vm` 대상 12대를 확인합니다. 수집이 끊긴 VM은 그룹 평균에서 빠지고 상세에 수집 실패가 표시됩니다. VM 전체 사용량은 쇼핑몰 등 앱 카드에 표시되는 파드 사용량과 집계 범위가 다릅니다.

운영 중인 VM 12대에는 부팅 시 시작하는 `team5-node-exporter.service`를 적용했습니다. 각 VM에서 `systemctl is-enabled team5-node-exporter`와 `systemctl is-active team5-node-exporter`로 자동 시작과 실행 상태를 확인합니다. 컨트롤 플레인의 `team5-grafana-port-forward.service`는 Kubernetes에서 Grafana가 다시 준비되면 내부망 주소의 연결을 재시도합니다. [내부망 Grafana](http://192.168.0.228:3000/d/team5-infra-onprem)

Kubernetes 데이터는 **Explore → Prometheus**에서 `up{job="worker-resource"}`로 워커 수집 상태를, `up{job="pod-metadata"}`로 파드 메타데이터 수집 상태를 확인합니다. VM 카드와 그래프의 CPU는 최근 5분 평균 사용률입니다. Kubernetes의 파드·컨테이너 CPU는 최근 2분 평균을 코어 단위로 표시합니다.

## 운영 구성 대조와 복원 준비 (#431)

2026-12-27 KST 검증 기록과 이 브랜치의 [Prometheus 설정](../../srcs/kubernetes/prometheus/components.yaml)을 기준으로 정리했다. 수집 작업은 11개, 경보 규칙은 예측 워커 5개와 구매 성능 1개, 기록 규칙은 5개다. 하나의 작업이 여러 대상을 수집할 수 있다.

| 범위 | 수집 작업 이름 |
|---|---|
| VM과 Kubernetes | `onprem-vm`, `onprem-storage-services`, `pod-metadata`, `worker-resource`, `worker-process` |
| 서비스와 소비자 | `rec-api`, `rec-conversion-worker`, `rec-redis-apply`, `rec-redis-lag` |
| 알림과 구매 성능 | `obs273-alertmanager`, `purchase-performance` |

### 배포 전 확인

1. `kubectl kustomize srcs/kubernetes/prometheus`와 `kubectl kustomize srcs/kubernetes/grafana`로 로컬에서 렌더링한다. Prometheus 디렉터리에는 코드 ConfigMap 생성기가 있으므로 디렉터리 전체에 `apply -f`를 쓰지 않는다. 실제 적용은 별도 승인 후 진행한다.
2. `default`의 `obs225-api`, `obs225-worker`, `obs225-redis`는 각각 backend 8000, conversion-request-worker 9108, redis-consumer 9110의 /metrics를 찾는 headless Service다. `kubectl -n default get endpointslices -l kubernetes.io/service-name=obs225-api`에서 주소를 확인하고 나머지 이름도 같은 방식으로 조회한다.
3. `kubectl -n default get deploy redis-consumer -o yaml`에서 RUN_ID와 REFINED_TOPIC의 ConfigMap 참조를 확인한다. 검증 당시 재생은 `nov-full-20261212-run`의 `nov-full-20261212`, `rec_behavior_clean`이다. 소비자 3개 로그에서 확인한 그룹은 `nov-full-20261212-redis-group`이다. 기존 수집기 값 `rehearsal-20261209-redis-group`은 가용성 0이었다. [로컬 수집기](../../srcs/kubernetes/prometheus/redis-lag.yaml)는 소비자의 두 키와 기본 그룹 규칙을 사용한다. 재생 변경 시 참조를 함께 교체한다. 복구 세대나 DATA06_REDIS_GROUP_ID 재정의가 있으면 할당 로그와 대조해 실제 그룹으로 지정한다. `rec-redis-lag`는 `obs273-redis-lag.default.svc:9111/metrics`를 수집한다. 실행 중인 환경변수는 ConfigMap만 바꿔도 갱신되지 않는다.
4. `default/team5-dockerhub` 및 `kube-system/team5-discord-webhook` Secret은 별도 관리한다. Alertmanager 파드에서는 `discord-bridge`만 후자의 `url` 키를 읽는다. Kubernetes 이벤트 알림기도 같은 Secret을 사용한다. 두 평가기는 `default/delta-state`를 읽기 전용으로 마운트하므로 바인딩과 지정 하위 경로를 확인한다. Alertmanager 자체의 무음 설정과 전송 이력은 `emptyDir`에 있고, Discord 메시지 번호와 마지막 상태는 별도 ConfigMap에 유지된다.
5. Prometheus에서 `count by(job) (up)`과 `up == 0`을 함께 본다. `team5_redis_consumer_lag_available == 1`과 동일 그룹·토픽의 파티션 0~5를 모두 확인해야 밀림을 해석할 수 있다. 예측 워커는 `rec_conversion_request_lag_available`도 파티션마다 확인한다. 경보 규칙 6개와 활성 Alertmanager를 확인한다. 수집 실패는 0건이 아니다.

### 설정만 바꿀 때의 검증과 원복

적용 전 현재 ConfigMap과 Deployment를 접근이 제한된 작업 폴더에 보관한다. 대상은 `kube-system/prometheus-config`, `kube-system/obs273-alertmanager-embed`와 각각의 Deployment다. 렌더링한 결과와 현재 설정의 차이를 확인한다. Secret, `obs273-discord-state`, `team5-discord-notifier-state`, `default/data-alerts-published`의 실행 중 데이터는 변경 대상에서 제외한다.

설정 변경이 승인된 경우에만 해당 ConfigMap을 갱신한다. 아래 명령은 파드에서 실제로 읽는 파일을 검사한다. 파일 내용이 변경본과 일치하고 해당 프로세스가 PID 1인지 확인하기 전에는 재로딩하지 않는다.

```sh
kubectl -n kube-system exec deploy/prometheus -c prometheus -- /bin/promtool check config /etc/prometheus/prometheus.yml
kubectl -n kube-system exec deploy/prometheus -c prometheus -- cat /proc/1/comm
kubectl -n kube-system exec deploy/obs273-alertmanager -c obs273-alertmanager -- /bin/amtool check-config /etc/obs273/alertmanager.yml
kubectl -n kube-system exec deploy/obs273-alertmanager -c obs273-alertmanager -- cat /proc/1/comm
```

수신 경로와 경보 조건을 함께 바꾼다면 Alertmanager를 먼저 준비한다. 아래 두 줄 중 변경한 서비스에만 실행한다. 코드·이미지·마운트·환경변수 변경에는 적용되지 않는다.

```sh
kubectl -n kube-system exec deploy/obs273-alertmanager -c obs273-alertmanager -- sh -c 'kill -HUP 1'
kubectl -n kube-system exec deploy/prometheus -c prometheus -- sh -c 'kill -HUP 1'
```

Prometheus에서 `prometheus_config_last_reload_successful`과 `alertmanager_config_last_reload_successful`이 각각 1이고 해당 서비스의 `*_config_last_reload_success_timestamp_seconds`가 갱신됐는지 확인한다. Targets, Rules, 활성 Alertmanager와 로그도 대조한다. 실패하면 다음 변경을 멈추고 해당 ConfigMap의 설정 키만 직전 값으로 되돌린 뒤 검사와 재로딩을 반복한다. 파드 교체가 필요한 변경은 별도로 승인받는다.

### Grafana 복원

[대시보드 목록](../../srcs/kubernetes/grafana/kustomization.yaml)은 파일 공급 방식의 9개를 등록한다. overview의 22501~22505는 두 API p95, 대체 응답, Redis 반영 지연, Kafka 밀림, 재시작을 표시한다. PostgreSQL 패널은 서버별 15초 표본을 사용하므로 순간 최대치나 거절 건수를 증명하지 않는다.

[시연용 JSON](../../srcs/kubernetes/grafana/dashboards/demo-monitoring.json)은 별도 관리되는 버전 4다. 기존 UID `team5-demo-monitoring`이 있으면 중복 등록하지 않는다. 복구 시 읽기 전용 PostgreSQL 데이터소스 UID `team5-conversion-readonly` 및 `prometheus`를 먼저 확인하고 Grafana 대시보드 가져오기에서 JSON을 선택한다. 재생 실행 ID와 실제 시연 세션 ID를 입력한다. DB 인증정보 및 시연 PC 접근 제한은 대시보드에 포함되지 않는다.

[추천 성능](http://192.168.0.228:3000/d/team5-rec-244-snapshot)은 **쇼핑몰 운영 현황 → 추천 성능**에서도 연다. `team5-conversion-readonly` 데이터 소스가 있어야 고정 SQL 집계가 표시된다. #244의 `nov-full-20261212` 11월 1~20일 UTC 재구성 결과와 `rehearsal-20261209`의 실제 노출은 분리해서 읽는다.

| 확인 항목 | 기준값 | 해석 |
|---|---|---|
| 이후 조회 적중률 | 14,274 / 69,237 = 20.62% | 관심 배치 공개 시각 확인, 추천 상위 10개 기준 |
| 조건부 적중률 | 29,457 / 124,617 = 23.64% | 공개 시각 미확인 구간이 있어 첫 집단과 합산하지 않는다. |
| 데모 클릭률 | 26 / 689 = 3.77% | 고유 노출별 반복 클릭 제외, `feedback_raw` v67 |

### 저장소 VM 수집기

[수집 파일](../../srcs/vm/monitoring/)은 .234에서 확인한 구성이다. Node Exporter의 textfile 경로는 `/run/team5-storage-restarts`다. `team5-pg-connections.sh`는 확장자를 빼고 `team5-pg-connections`로 설치한다. 실행 파일은 `/usr/local/libexec/`, 유닛은 `/etc/systemd/system/` 기준이다. Linux로 옮길 때 LF와 셸 실행 권한을 유지한다.

- 기존 VM은 `systemctl status team5-storage-restarts.timer`로 확인한다. 복원용 템플릿은 기존 단일 타이머와 동시에 실행하지 않는다. VM별로 `team5-storage-restarts@redis-server.timer`, `team5-storage-restarts@patroni.timer`, `team5-storage-restarts@kafka.timer` 중 하나를 사용한다. 20초마다 현재 부팅 journal의 성공 기동 수에서 1을 뺀다. 기록이 유실되면 전체 재시작 수는 불명이며 NRestarts는 자동 재시작만 나타낸다.
- PostgreSQL VM에서는 `systemctl status team5-pg-connections.timer`도 확인한다. PostgreSQL 18 로컬 소켓과 postgres 사용자, 15초 주기를 사용한다. `team5_pg_sample_success == 1` 및 45초 이내 표본을 확인한다. `journalctl -u team5-pg-connections.service -n 20`에서 실패 원인을 조사한다.

## 구매 성능과 품질·드리프트 확인 (#274)

### 구매 전환 모델 성능 (#242)

[구매 성능 수집기](../../srcs/kubernetes/prometheus/purchase/components.yaml)는 data06 이미지를 재사용하는 독립 파드다. 시작할 때 `delta-state`의 `exports/ml08-nov-full-cutoff-20191121-20261216-a1/` 아래 `export-report.json`과 `purchase/prediction_outcomes/`의 Parquet 128개를 읽는다. [계산 코드](../../srcs/kubernetes/prometheus/purchase/exporter.py)는 한 방문의 예측 가중치 합이 1이 되도록 계산한다. Prometheus는 `http://purchase-exporter.default.svc:9112/metrics`를 15초마다 읽지만 평가 대상 시간은 자동으로 이동하지 않는다.

```sh
kubectl -n default get deploy,svc purchase-exporter
kubectl -n default get endpointslices -l kubernetes.io/service-name=purchase-exporter
kubectl -n default logs deploy/purchase-exporter --tail=30
```

Prometheus에서 다음 식을 한 줄씩 실행한다. `up`은 1, 수집 표본은 4개여야 한다. 마지막 식은 네 지표가 각각 한 번씩 나오는지 확인한다. `run_id=nov-full-20261212`, `model_version=conversion-2026.12.03-1`, `window_start`가 모두 일치해야 한다.

```promql
up{job="purchase-performance"}
scrape_samples_scraped{job="purchase-performance"}
{job="purchase-performance",scope="shared-test",test="true",__name__=~"team5_purchase_.*"}
```

| 지표 | 2019-11-02 00시 UTC 기본 구간 | 같은 날 19시 UTC 시험 구간 |
|---|---:|---:|
| `team5_purchase_average_precision` | 0.215126 | 0.084758 |
| `team5_purchase_brier` | 0.039082 | 0.043763 |
| `team5_purchase_scored_visits` | 228 | 1,055 |
| `team5_purchase_eligible` | 1 | 1 |

`PurchaseQualityDrop`은 동일한 평가 구간에 네 지표가 하나씩 있고, 방문 10건 이상에 `eligible=1`인 경우에만 판정한다. AP ≤ 0.09363704354011415 또는 Brier ≥ 0.10724742616266172가 1분 지속되면 발동한다. `origin=purchase-monitor`, `job=purchase-performance`, `scope=shared-test`, `test=true`를 확인한다. 최초 전달 대기는 10초, 그룹 변경 간격은 15초, 반복 간격은 4시간이다.

2026-12-27 수신 시험에서 19시 구간으로 전환하는 시험 시작부터 Discord 도착까지 **141.612초**가 걸렸다. 수집기에서 19시 지표를 직접 확인한 시점부터는 108.214초, Prometheus 최초 수집부터는 86.355초였다. 모두 5분 이내였다. 이후 `--window`를 `2019-11-02T00:00:00+00:00`으로 복구하고 기존 카드의 해제 표시를 확인했다. 재시험은 수집기 파드 교체와 실제 발송을 수반한다. 승인을 받은 경우에만 19시로 바꾸고, 시험 후 원래 인자와 네 지표 및 경보 해제를 다시 확인한다.

### 일별 품질과 입력 분포 (#246)

[입력 형식과 제출 절차](../../srcs/kubernetes/prometheus/data-alerts/README.md)에 따라 완료된 일 배치 Job과 해당 날짜의 분포 JSON을 짝지어 준비한다. 기존 DAG는 이 입력을 자동 제출하지 않는다. 아래 마지막 명령은 Job 조회와 `pods/exec` 권한으로 클러스터의 평가기에서 미리보기를 실행한다. ConfigMap을 변경하거나 알림을 보내지 않는다. `JOB_NAME`에는 완료된 게시 Job 이름을, `REPORT_JSON`에는 같은 날의 로컬 JSON 파일 경로를 넣는다.

```sh
kubectl -n default get jobs -l app=day-close
kubectl -n default logs deploy/data-alerts --tail=20
python3 -B srcs/kubernetes/prometheus/data-alerts/submit.py "$JOB_NAME" "$REPORT_JSON"
```

실제 제출은 별도 승인 후에만 같은 명령에 `--publish`를 붙인다. `default/data-alerts-published`의 `report.json`이 `/published/report.json`에 전달되면 평가기가 PVC의 `day-close/<run_id>/<day_utc>/r<revision>/quality/attempt-<audit_attempt>/verification.json`과 대조한다. 실행·일자·시도·Delta 버전이 어긋나면 원본을 확인한다. 평가기의 조회 주기는 3초, 같은 입력의 재평가 주기는 60초다. 별도로 ConfigMap 전달 시간이 걸리므로 다음 날짜로 넘어가기 전에 평가 로그에서 해당 날짜를 확인한다.

- [품질 기준](../../srcs/kubernetes/prometheus/data-alerts/local-limits.json)은 카테고리 ID·코드, 브랜드, 가격의 결측률 한도를 각각 1%, 40%, 30%, 1%로 둔다. 가격 0 비율은 1%, 세션 p99는 3,600초다. 초과 또는 값 누락을 점검한다. [필수 검사](../../srcs/kubernetes/prometheus/data-alerts/required_event_checks.txt)는 2019-11-18부터 `source_identity_contract`를 포함한 11개이며 이전은 10개다.
- [드리프트 시험 기준](../../srcs/kubernetes/prometheus/data-alerts/alert-policy.local.json)은 기준과 당일 표본이 각각 1,000건 이상일 때 사용한다. 경고·심각 경계는 PSI 0.10/0.25, JS(bits) 0.05/0.10, 결측률 증가 5/10%p, 신규 범주 비율 5/20%다. 경계값을 포함한다. 이 실험 기준은 학습이나 배포의 승인 기준을 바꾸지 않는다.
- [평가기](../../srcs/kubernetes/prometheus/data-alerts/dispatch.py)가 `origin=data-pipeline`으로 `team5_data_quality`, `team5_data_input_drift`, `team5_data_monitoring_unavailable`을 Alertmanager의 `/api/v2/alerts`로 직접 보낸다. 최초 대기 5초, 그룹 변경 간격 15초, 반복 간격 4시간이다. 평가기 중단이나 통신 오류로도 경보가 만료될 수 있으므로 해제 표시에 더해 평가 로그를 확인한다.

2026-12-27 시험에서는 11월 14일 세션 p99 4,547초와 `event_hour_utc` PSI 0.250398에 대한 Discord 도착을 각각 10.929초와 11.332초에 확인했다. 이 기록은 과거 입력으로 검증한 결과다. 새 일자의 품질 상태는 해당 일자의 게시본으로 확인한다.

## Discord 이벤트 알림

`K8s 운영`은 컨테이너 오류와 종료 사유, HPA 목표 복제 수 변경을 Discord에 보냅니다. 오류 카드에서 네임스페이스와 파드 이름을 확인한 뒤 `kubectl -n "$NS" describe pod "$POD"`로 이벤트를 조회합니다. 파드 생성·삭제는 Kubernetes 이벤트에서 확인합니다. `default` 네임스페이스의 `cloudflared` 로그에서 Quick Tunnel 주소가 바뀌면 `/store/`의 정상 응답을 확인한 뒤 새 주소를 알립니다. 관측한 이벤트와 전송 대기 메시지는 `team5-discord-notifier-state` ConfigMap에 기록합니다.

### 예측 워커 경보의 중복 억제와 해제 표시

[Alertmanager 설정](../../srcs/kubernetes/prometheus/alertmanager-discord.yaml)에서 허용한 예측 워커·구매 성능·데이터 경보는 같은 파드의 `127.0.0.1:9187/alerts`로만 전달한다. 직접 Discord로 보내는 수신기를 함께 켜면 중복된다. [카드 코드](../../srcs/kubernetes/discord-notifier/embed/cards.py)는 [메시지 처리기](../../srcs/kubernetes/discord-notifier/embed/bridge.py)가 사용한다. `kube-system/obs273-alertmanager`는 단일 복제본과 Recreate 방식을 유지한다.

- 최초 경보는 한 장을 만들고, 같은 그룹의 내용이 그대로면 건너뛴다. 수치가 달라지거나 마지막 경보가 해제되면 기존 카드를 수정한다. 경보 해제는 정상 응답 확인과 구분한다. Discord 수정이 새 메시지 알림을 발생시키지는 않는다.
- 워커 경보는 첫 대기 5초, 묶음 변경 간격 5분, 반복 4시간이다. 해제 반영까지 묶음 간격만큼 걸릴 수 있다. 수신 시험용 `team5_observability_273_smoke`와 `team5_test=true` 조합만 각각 2초, 5초, 10초를 사용한다.
- `obs273-discord` 계정은 `obs273-discord-state`에만 get·patch 권한이 있다. 그룹 해시, 메시지 번호, 시작 시각, 해제 여부, 내용 해시를 저장한다. 이 ConfigMap의 `state.json`을 비우거나 이전 사본으로 덮어쓰지 않는다. Discord가 최초 전송을 수락한 직후 번호 저장 전에 프로세스가 종료되면 재전송될 수 있다.
- 운영 확인은 아래 읽기 명령으로 한다. 2/2 Ready와 로그의 `created`, `skipped`, `updated`를 확인한다. 재배포할 때는 코드 ConfigMap과 전용 계정·권한·설정·Deployment를 함께 검토한다. Prometheus 디렉터리 전체 적용은 다른 수집기와 규칙까지 변경할 수 있다.

```sh
kubectl -n kube-system get pods -l app=obs273-alertmanager
kubectl -n kube-system logs deployment/obs273-alertmanager -c discord-bridge --tail=30
kubectl -n kube-system get configmap obs273-alertmanager-embed obs273-discord-state
kubectl -n kube-system get role obs273-discord -o yaml
```

2026-12-27 16:33 KST에 Alertmanager로 시험 경보 한 그룹을 보내 최초 생성, 동일 경보 억제, 해제 후 동일 메시지 수정까지 확인했다. 실제 워커 장애를 발생시키지 않았다. 기존 직송 설정 `obs273-alertmanager`는 복구용으로 보존했다. 원복 승인 후에는 변경 직전의 파드 템플릿을 복구하고, 동일 경보를 직송과 내부 수신기에 동시에 전달하지 않도록 확인한다.

### Kubernetes 이벤트 알림 설정

운영 웹훅 주소는 관리자가 접근할 수 있는 로컬 파일로 준비합니다. 아래는 `infra/`에서 최초 설치를 승인받은 경우에만 실행합니다. 운영 중에는 마지막 로그 조회 명령만 사용합니다.

```sh
kubectl -n kube-system create secret generic team5-discord-webhook --from-file=url=/path/to/webhook-file
kubectl apply -k srcs/kubernetes/discord-notifier/
kubectl -n kube-system logs deployment/team5-discord-notifier
```

Discord 웹훅은 외부 HTTPS 연결을 사용합니다. Secret 생성은 최초 설치 때만 필요합니다. 이 구성은 Grafana Alerting에 같은 발송 규칙을 추가하지 않습니다. 실제 시험은 수신 채널과 발송 범위를 승인받은 뒤 진행하고 웹훅 주소나 토큰을 검증 기록에 남기지 않습니다.
