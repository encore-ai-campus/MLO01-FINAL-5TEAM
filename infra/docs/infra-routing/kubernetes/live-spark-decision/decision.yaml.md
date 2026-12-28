# 실시간 웹 행동 판정기

| 항목 | 내용 |
|---|---|
| 경로 | [decision.yaml](../../../../srcs/kubernetes/live-spark-decision/decision.yaml) |
| 시그니처 | `ConfigMap/live-decision-resources-216-k03-v1` · `Deployment/live-spark-decision` |
| 파라미터 | default, Recreate 1개, 드라이버 k8s-02 1코어, 실행기 k8s-03 2코어 1개, 100ms 트리거, 상태 파티션 2개 |
| 호출 | `spark-submit`이 `spark-resources.conf`와 `decision-executor.yaml`을 읽고 `stream.py --stage decision --live-action-clock`을 실행한다. `live-web-20261214-run`과 `nov-full-20261212-run`을 참조한다. |
| 기능 | 실시간 웹 행동을 판정하고 기존 RustFS 체크포인트와 PVC 상태를 이어간다. [전환 전후 확인](../../../kubernetes/data-pipeline.md#실시간-웹-행동-판정) |
