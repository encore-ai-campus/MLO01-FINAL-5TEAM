# #283 시험 판정 저장소

| 항목 | 내용 |
|---|---|
| 경로 | [decision-nfs.yaml](../../../../../srcs/kubernetes/overlays/replay-283-1218/decision-nfs.yaml) |
| 시그니처 | `PersistentVolume/replay-283-1218-decision-283-k02-checkpoint · PersistentVolume/replay-283-1218-decision-283-k02-order · PersistentVolumeClaim/decision-283-k02-checkpoint · PersistentVolumeClaim/decision-283-k02-order` |
| 파라미터 | DECISION_283_NFS_SERVER, 1Gi, 128Mi |
| 호출 | NFS 4.1, hard, TCP |
| 기능 | 처리 순서와 체크포인트를 각각 보존한다. [복구 절차](../../../../kubernetes/replay-283-1218.md) |
