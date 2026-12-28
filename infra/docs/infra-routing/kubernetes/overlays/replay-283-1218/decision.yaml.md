# #283 시험 판정 판정기

| 항목 | 내용 |
|---|---|
| 경로 | [decision.yaml](../../../../../srcs/kubernetes/overlays/replay-283-1218/decision.yaml) |
| 시그니처 | `Deployment/spark-decision-283` |
| 파라미터 | k8s-02, local[2], Recreate 1개 |
| 호출 | spark-submit, data-run-283, replay-283-1218-hadoop, replay-283-1218-rustfs, backend-283-image-pull |
| 기능 | 두 PVC와 고정 JSON을 연결한다. [복구 절차](../../../../kubernetes/replay-283-1218.md) |
