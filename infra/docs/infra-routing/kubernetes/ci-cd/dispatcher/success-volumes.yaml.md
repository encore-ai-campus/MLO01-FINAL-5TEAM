# CI·CD 성공 기록 전용 볼륨

| 항목 | 내용 |
|---|---|
| 경로 | [success-volumes.yaml](../../../../../srcs/kubernetes/ci-cd/dispatcher/success-volumes.yaml) |
| 시그니처 | `PersistentVolume/team5-ci-success` · `PersistentVolumeClaim/team5-ci-success` · `PersistentVolume/team5-cd-success` · `PersistentVolumeClaim/team5-cd-success` |
| 파라미터 | k8s-02, ci-cd, 64Mi, ReadWriteOnce, Retain |
| 호출 | team5-ci-success, team5-cd-success |
| 기능 | 두 잡의 성공 기록을 독립 로컬 PV와 PVC에 보관한다. |
