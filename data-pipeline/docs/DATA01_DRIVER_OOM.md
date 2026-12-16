# 데이터01 하루치 첫 실행의 Delta 드라이버 OOM

## 실제 관찰

실행 `vm167day-3973674b23`, 코드 `1f8abab`, 팀 클러스터 실행기2개, Delta 드라이버1536MiB/실행기각768MiB, Delta30초/4000, RustFS 체크포인트, Redis직접읽기. 원본은 공용2% 표본119424건과 워밍업20건이다.

- Delta 드라이버 로그에 `Java heap space`가 발생하고 해당 드라이버 UI가 응답하지 않았다. 판정·Redis는 계속 처리했다. 실행기의 문제로 단정하지 않는다.
- 해당 드라이버의 `jcmd GC.heap_info`: 총1572864KiB 중1562607KiB 사용. 힙 덤프는 만들지 않았으며 클래스 개수만 수집했다.
- 클래스 집계: `BestEffortLazyVal` 8,498,500개, `AttributeReference` 507,457개, Delta Snapshot223개, SQLExecutionUIData1000개. 스냅샷·실행 계획 메타데이터 축적을 줄이는 안을 시험한다. 이 집계만으로 각 설정의 독립적인 원인 기여도를 확정하지 않는다.

## 같은 메모리로 복구

생산자·판정·Redis는 재시작하지 않고 Delta 드라이버만 같은1536MiB·원본/정제토픽·표·체크포인트로 재기동했다. 아래 설정을 줄이고 실제 Delta4.4.1의 설정 키/default50/effective10을 확인했다.

| 설정 | 기본 정의 | 시험 설정 | 환경변수 |
|---|---:|---:|---|
| spark.databricks.delta.maxSnapshotLineageLength | 50 | 10 | DATA06_DELTA_SNAPSHOT_LINEAGE |
| spark.sql.ui.retainedExecutions | 1000 | 20 | DATA06_UI_RETAINED_EXECUTIONS |
| spark.ui.retainedJobs | 1000 | 20 | DATA06_UI_RETAINED_JOBS |
| spark.ui.retainedStages | 1000 | 50 | DATA06_UI_RETAINED_STAGES |
| spark.ui.retainedTasks | 100000 | 1000 | DATA06_UI_RETAINED_TASKS |
| spark.sql.streaming.ui.retainedProgressUpdates | 100 | 20 | DATA06_UI_RETAINED_PROGRESS |

명시한 spark-submit 설정은 유지하고, 그렇지 않으면 환경변수/기본값을 적용한다. 잘못된 환경변수는 시작 전에 거부한다. 원본·정제·피처 보관 기간, Delta 버전, 이벤트 ID, 늦음/중복 판정, 재학습 표는 바꾸지 않는다. Snapshot 계보를 짧게 유지하면 재구성 읽기 비용이 늘 수 있어 장시간 검증이 필요하다.

복구 후 원본119444·정제119444·피처119419행까지 따라잡았다. 통과119419행(측정119399+워밍업20)의 실제 Redis ACK 중복/누락과 Delta 누락/중복은0, 이벤트별 Delta 피처 재계산 차이0이다. 늦음25건은 조회24·장바구니1이고 원본/정제에는 남는다. 복구 뒤 적은 배치를 처리한 시점의 힙은614869KiB였으며, 최초2시간 실행과 같은 조건의 메모리 절감률로 해석하지 않는다.

## 첫 실행의 수치 해석

OOM·드라이버 복구·설정 변경이 섞였으므로 **정상 트리거 비교의 한 조건으로 쓰지 않는다.** 보관된 Kafka 원본 메타데이터와 Redis ACK로 대조한 진단값은 통과119399건 p95 12.244초/p99 15.444초, 60초 이내 Delta 동기화113260/119399건이다. 모두 목표 미달이다. 이미 정리된 Redis의 실시간 조회 일치는 확인했다고 표시하지 않는다.

생산자 콜백1건에서 offset이 비어 있었지만 실제 Kafka 원본과 같은 이벤트 ID가 확인됐다. 검증은 소비한 원본 Kafka 위치·타임스탬프를 기준으로 하고, 콜백 위치가 있는 건은 모두 대조한다. offset 누락을 메시지 유실로 보거나 임의 위치로 채우지 않는다.

새 실행·새 체크포인트에서 위 설정을 세 조건 모두 고정하고 하루치0초/500ms/1초를 다시 비교한다. 통과·늦음 모집단과 공통 통과 대상의 지연을 함께 제공한다. 후처리 실패 시 전용 Redis를 남겨 재조회할 수 있게 한다. 결과가 나올 때까지 장시간 안정성·성능 목표 통과로 표시하지 않는다.

새 비교의 생산자 키 분배도 운영 재생기와 같은 `murmur2_random`으로 맞춘다. 첫 진단 실행의 시험 도구는 SHA-256으로 파티션을 지정했으므로, 이 차이까지 포함해 첫 실행과 새 실행을 단일 변수 개선으로 비교하지 않는다. 새 세 조건 사이에는 같은 입력·분배·설정·코드를 유지한다.

설정 근거: [Spark4.2 설정](https://dlcdn.apache.org/spark/docs/4.2.0/configuration.html), [DeltaLog의 Snapshot 계보 설명](https://github.com/delta-io/delta/blob/master/spark/src/main/scala/org/apache/spark/sql/delta/DeltaLog.scala). Delta 내부 설정은 사용 중인4.4.1 런타임에서 키와 기본값을 직접 확인했다.
