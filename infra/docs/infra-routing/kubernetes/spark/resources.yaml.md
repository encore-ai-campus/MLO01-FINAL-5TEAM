# 실시간 Spark 자원 설정

| 항목 | 내용 |
|---|---|
| 경로 | [resources.yaml](../../../../srcs/kubernetes/spark/resources.yaml) |
| 시그니처 | `v1 ConfigMap` · `spark-streaming-resources` |
| 파라미터 | 드라이버 1개에 1500m·3 GiB, 실행기 2개에 각각 2000m·4 GiB. 메모리는 힙과 오버헤드의 합계다. |
| 호출 | [행동 판정](../../../../srcs/kubernetes/spark/decision.yaml)과 [Delta 적재](../../../../srcs/kubernetes/delta/deployment.yaml)의 드라이버 파드가 `spark-resources.conf`를 마운트해 `spark-submit --deploy-mode client --properties-file <마운트한 경로>`로 읽는다. |
| 기능 | Spark 앱 한 개의 파드 CPU 요청과 메모리를 지정한다. Kafka에서 Redis로 쓰는 Python 컨슈머는 별도 프로세스다. |
