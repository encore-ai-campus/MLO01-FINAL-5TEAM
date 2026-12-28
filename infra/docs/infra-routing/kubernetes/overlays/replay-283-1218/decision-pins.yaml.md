# #283 시험 판정 고정 파일

| 항목 | 내용 |
|---|---|
| 경로 | [decision-pins.yaml](../../../../../srcs/kubernetes/overlays/replay-283-1218/decision-pins.yaml) |
| 시그니처 | `ConfigMap/decision-283-k02-pins` |
| 파라미터 | immutable, subPath |
| 호출 | decision-spark-contract.json, decision-spark-checkpoint.location.json |
| 기능 | 처리 계약과 위치를 읽기 전용으로 제공한다. [복구 절차](../../../../kubernetes/replay-283-1218.md) |
