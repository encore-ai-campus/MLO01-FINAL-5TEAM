# kubernetes/onprem/delta-state-nfs.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [delta-state-nfs.yaml](../../../../srcs/kubernetes/onprem/delta-state-nfs.yaml) |
| 시그니처 | `PersistentVolume/onprem-delta-state` · `PersistentVolumeClaim/delta-state` |
| 파라미터 | `v1` · `storageClassName=` · `default` · `ReadWriteMany` · `9Gi` |
| 호출 | 정적으로 식별된 직접 참조 없음 |
| 기능 | `PersistentVolume/onprem-delta-state` · `PersistentVolumeClaim/delta-state`의 클러스터 리소스 구성을 정의한다. |
