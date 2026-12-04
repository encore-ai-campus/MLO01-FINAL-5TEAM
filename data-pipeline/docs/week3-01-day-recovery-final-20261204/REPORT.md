# 세 조건·장애 복구 최종 보고서

실행 `vm167day-582ef7cfc0` · 생성 UTC 2026-12-04T06:14:14.269217+00:00

**세 조건 전체 완료: True. p95≤3초·p99≤5초 모두 통과: False. 전체 누락·중복0 확인: True.**

| 조건 | 상태 | p95초 | p99초 | Redis누락/중복 | Delta누락/중복 |
|---|---|---:|---:|---:|---:|
| asap | 완료·무장애비교 제외 | 10.820 | 11.898 | 0/0 | 0/0 |
| 500ms | 완료·무장애비교 제외 | 62.823 | 148.503 | 0/0 | 0/0 |
| 1s | 완료·무장애비교 제외 | 15.864 | 32.127 | 0/0 | 0/0 |

## 장애·복구

- 2026-12-03T15:17:24.042816+00:00 / vm167day-582ef7cfc0-caseasap-delta: Delta/Spark Java heap exhaustion. 자동재시작 시도 1.
- 2026-12-04T00:38:18.266883+00:00 / vm167day-582ef7cfc0-case500ms-decision: Kafka publish acknowledgement timeout. 자동재시작 시도 1.
- 2026-12-04T02:07:23.080190+00:00 / vm167day-582ef7cfc0-case500ms-delta: Delta/Spark Java heap exhaustion. 자동재시작 시도 1.
- 2026-12-04T03:34:34.423335+00:00 / vm167day-582ef7cfc0-case500ms-decision: unclassified worker exit. 자동재시작 시도 1.
- 2026-12-04T03:34:34.451128+00:00 / vm167day-582ef7cfc0-case500ms-delta: unclassified worker exit. 자동재시작 시도 1.
- 2026-12-04T03:34:34.478316+00:00 / vm167day-582ef7cfc0-case500ms-redis: unclassified worker exit. 자동재시작 시도 1.
- 2026-12-04T05:52:51.548146+00:00 / vm167day-582ef7cfc0-case1s-delta: Delta/Spark Java heap exhaustion. 자동재시작 시도 1.

감독재연결에 따른 작업3개 시작은 추가 자연장애로 세지 않는다. 이전 별도시도 vm167day-3973674b23의 Delta OOM·수동복구는 별첨 장애보고서에 구분했다.

0.5초의 Kafka발행 실패 배치107건: Redis/정제Delta/피처이력 누락·중복0. 재시작감지→Redis 101.591초, Spark배치커밋 101.896초. 이107건 증빙과 각조건 하루전체검증은 구분한다.

## 조건과 판정 한계

- 같은 공용2% 하루119424건·10배속, 워밍업20건은 지연집계제외. Redis직접읽기, Delta30초/4000, 드라이버1536MiB·앱별실행기2개/각768MiB, 상태2파티션, RustFS체크포인트·NFS Delta 시험표.
- Delta의 Java heap space와 판정의 Kafka 확인타임아웃은 다른 장애다. Kafka 내부 코디네이터 원인은 미확정이다. 자동복구 성공은 무장애 안정성이나 지연목표 충족을 뜻하지 않는다.
- 기본 지연은 통과한 요청의 측정값이다. 늦음/중복 등 제외 건수, 전체입력분모의 신선도, 공통통과·동일세션 대상 비교는 각 verification.json과 trigger_comparison에 별도 기록한다.
- 0.5초 중 같은 VM의 ML05품질검사와 S3검증도구가 병렬실행되어 완전격리비교가 아니다. 장애·수동복구 조건과 함께 정상무장애 비교에서 분리한다. 병렬부하가 Kafka오류의 직접원인이라는 주장은 하지 않는다.
- 시계교정을 별도 실시하지 않았다. 구간별음수값과 목표판정은 원본보고서에 그대로 보존한다. 단일구간p95를 합해 전체p95로 계산하지 않는다.
- 목표미달·미완료를 성공으로 바꾸거나 카드Done·PR병합·타인메시지 게시를 하지 않는다. Python컨슈머가 Redis에서 안정적이었다는 사실만으로 Spark의 모든역할을 대체할 수 있다고 결론 내리지 않는다.
