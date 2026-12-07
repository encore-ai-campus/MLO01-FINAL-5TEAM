# PM 통합 테스트용 파이프라인 배포

2026-12-07 / Issue #216

## 반영 범위

- `data06/spark_decision.py`: 검증을 기존 이벤트 ID 소유자 처리 안에서 실행하는 선택 옵션. Row/dict 입력을 같은 규칙으로 검증한다.
- `data06/refined.py`: `--decision-inline-metadata`, 새 실행 계약 표시, 원본 위치별 구간 계측.
- `tests/test_inline_decision_metadata.py`: 통과·형식1/2 화면·loadtest·잘못된 입력·교차 키 중복·30분 경계·늦음 회귀 검사. Spark/Delta가 없는 로컬에서는 skip되며, 실제 팀 이미지에서는 실행했다.
- 새 상태 버퍼 코드는 포함하지 않았다. 다른 담당자의 웹·ML·Airflow·infra 소스는 변경하지 않았다.

## 실제 공용 배포

판정 Deployment `spark-decision`만 중지·교체·재기동했다. 같은 체크포인트에 드라이버 둘이 동시에 접근하지 않도록 기존 드라이버와 실행기 종료 후 교체했다. 코드 전달은 불변 ConfigMap `pipeline-pm-20261207-ffef256d`와 드라이버/실행기 파일 마운트로 관리했다. 기존 이미지 태그·공통 자원 ConfigMap·다른 담당 YAML은 변경하지 않았다. 이미지에 들어 있던 Delta 경로 분기 코드는 보존한 런타임 파일을 사용했다. 실제 파일 해시는 JSON 기록에 있다.

판정에 적용한 설정:

```text
spark.sql.streaming.checkpointFileManagerClass=org.apache.spark.sql.execution.streaming.checkpointing.FileSystemBasedCheckpointFileManager
spark.hadoop.spark.sql.streaming.checkpointFileManagerClass=org.apache.spark.sql.execution.streaming.checkpointing.FileSystemBasedCheckpointFileManager
```

**현재 실행은 기존 호환 모드다.** `nov-sample-01`의 실행 ID·원본/정제 토픽·기존 체크포인트와 상태 저장 모드는 유지했다. `--decision-inline-metadata`와 `--decision-changelog`는 기존 실행에 추가하지 않았다. 파일 관리자는 적용됐지만, 오늘 최적화된 모든 설정을 활성화한 배포라고 표현하면 안 된다.

검증 통합 옵션을 사용할 다음 재생은 새 실행 ID·새 토픽·새 체크포인트·그 실행에 맞는 초기 적재를 준비한 뒤 시작해야 한다. 기존 실행의 계약 파일을 고쳐 우회하지 않는다. 이번에는 새 재생이나 초기 적재·공유 Redis 비우기를 수행하지 않았다.

## 기동 확인 결과

- 판정 드라이버와 실행기2개 정상 기동. 드라이버/실행기 모두 릴리스 코드 SHA-256 일치.
- FileSystem 파일 관리자 두 설정을 실제 Spark 런타임에서 확인.
- 기존 RustFS 체크포인트를 읽어 쿼리가 시작됐고 시작 오류 없음.
- 실제 팀 이미지에서 회귀 unittest1개(규칙12항목) 실행·통과. 추가 Spark JVM이나 Kafka 이벤트는 생성하지 않았다.
- 배포 전후 두 Kafka 토픽의 끝 위치 동일. 새 재생·성능 시험 없음.
- Delta·Redis Deployment UID와 generation이 동일하고 각 Ready1 유지. Redis DB/키, 토픽 설정, RustFS 권한, 웹/ML/Airflow 배포는 변경하지 않았다.
- 공유 배포는 기존21건 상태를 유지한다. 새 릴리스의 실서비스 지연이나 PM 통합 시나리오 전체 완료를 이번 기동 확인으로 주장하지 않는다.

## 오늘 성능 자료 읽는 방법

`today-performance.json`은 기존에 완료한 고정2,000건·10배속 비교다. 각 변경에서 대조군을 다시 측정했으므로 행별 개선 폭을 합산하거나 첫 값과 마지막 값의 차이를 통제된 누적 개선으로 제시하면 안 된다.

| 변경 | p95 전 → 후(초) | p99 전 → 후(초) |
|---|---:|---:|
| 파일 관리자 FileContext → FileSystem | 7.1771 → 5.6364 | 8.8744 → 7.4141 |
| 별도 Python 검증 단계 통합 | 6.4995 → 5.4438 | 8.2479 → 7.6453 |
| 상태 버퍼 실험(기본 적용 제외) | 5.2520 → 5.1211 | 6.9108 → 6.2219 |

상태 버퍼는 행동 Kafka→판정 p95가4.8191→4.8581초로 개선되지 않아 제외했다. 최종 지연이 소폭 감소한 것만으로 Spark 개선을 주장하지 않는다. 기존 시험의 Redis/Delta 누락·중복 반영은0이고, 재기동 후 같은 이벤트 재전송도duplicate·추가 피처 반영0이었다. p95 3초/p99 5초 목표는 아직 미달이다. 현재 공용 실행은 위 시험과 설정이 완전히 같지 않으므로 해당 수치를 배포 후 실측으로 사용하지 않는다.

## 되돌리기와 다음 통합

기존 판정 배포 템플릿은 컨트롤 플레인의 `/home/control-plane/pipeline-releases/pipeline-pm-20261207-ffef256d/spark-decision.before.json`에 권한0600으로 보관했다. 되돌릴 때는 판정만0개로 내리고 드라이버·실행기 종료를 확인한 뒤 백업의 `spec.template`을 복원하고1개로 기동한다. 실행 ID·토픽·체크포인트는 보존한다. Delta·Redis를 함께 내리거나 저장 데이터를 지우는 절차는 포함하지 않는다.

다음 이미지 빌드 시 인프라 담당은 기존 이미지의 저장소 경로 설정을 보존하고 이 PR의 파이프라인 소스를 포함해야 한다. 이번 PR은 인프라 배포 정의나 다른 담당 파일을 대신 수정하지 않는다.
