# 워커별 Process Exporter

| 항목 | 내용 |
|---|---|
| 경로 | [components.yaml](../../../../srcs/kubernetes/process-exporter/components.yaml) |
| 시그니처 | `kube-system/process-exporter` DaemonSet, `process-exporter-config` ConfigMap |
| 파라미터 | Linux 워커당 파드 1개, CPU `100m`, 메모리 `64Mi`, 수집 포트 `9256` |
| 호출 | 워커의 `/proc`를 읽기 전용 `/host/proc`에서 조회한다. [Prometheus](../prometheus/components.yaml.md)의 `worker-process` 작업이 각 파드의 `/metrics`를 읽는다. |
| 기능 | 설정에 정의된 프로세스 그룹별로 CPU 누적 시간, 상주 메모리(RSS), 프로세스 수를 기록할 수 있게 한다. |
