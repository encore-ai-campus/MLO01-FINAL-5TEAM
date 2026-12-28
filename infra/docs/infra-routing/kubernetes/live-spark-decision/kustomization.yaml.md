# 실시간 판정기 렌더링

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/live-spark-decision/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | `resources` |
| 호출 | [decision.yaml](decision.yaml.md) |
| 기능 | 실시간 판정기 Deployment와 전용 ConfigMap만 렌더링한다. 재생용 리소스와 공유 저장소는 포함하지 않는다. |
