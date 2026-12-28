# SparkApplication 공통 리소스

| 항목 | 내용 |
|---|---|
| 경로 | [Kustomization](../../../../../srcs/kubernetes/spark-operator/streaming/Kustomization) |
| 시그니처 | `Kustomization` |
| 파라미터 | `resources` |
| 호출 | `decision.yaml` · `delta.yaml` |
| 기능 | 두 중지된 리소스를 로드한다. 앱별 CD 패치가 다른 리소스를 제외한다. |
