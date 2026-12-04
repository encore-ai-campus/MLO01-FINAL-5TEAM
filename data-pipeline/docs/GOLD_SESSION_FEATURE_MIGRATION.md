# gold_session_feature 전환과 이전 검증

2026-12-04. #167 PM 요청의 별도 변경본. #182 병합(2026-12-04 12:10 KST) 뒤 최신 dev `e46f3d3` 기준으로 분리했다. 병합된 안전 TTL 수정은 유지하고 실행 중인 VM 시험 코드는 수정하지 않았다.

## 이름과 호환 범위

| 대상 | 전환 규칙 |
| --- | --- |
| 세션 피처 Delta 표·경로 마지막 이름 | `feature_history` → `gold_session_feature` |
| 감사·학습 요청의 버전 맵 | 해당 표를 포함하면 `delta_versions.gold_session_feature` 사용 |
| Python 모듈 | `feature_history.py` 유지. 계산 규칙 변경 없음 |
| 측정·복구 영수증의 `feature_history_rows` | 기존 소비자와 영수증 호환을 위해 유지. 표 이름이나 버전 맵 키가 아닌 행 수 필드 |
| 기발행 품질 감사 | 수정하지 않음. 새 표를 검사할 때 새 감사 시도·스냅샷에 실제 검사한 표별 버전 기록 |

writer, 검증기, 재시작 시험, VM 실행 도구의 표 경로와 Dockerfile을 맞췄다. 이름 상수와 이전 도구는 `data06/session_feature_tables.py`, `data06/migrate_session_feature.py`에 있다. 기존 표만 있는데 새 표가 없으면 writer 시작을 거부한다. 기존 체크포인트로 빈 새 표부터 쓰는 사고를 막는다.

## 기존 표 이전 방법

원본을 삭제하거나 재작성하지 않고 Delta 디렉터리를 새 경로에 복사한다. `_delta_log`, Parquet 및 남아 있는 이전 버전 파일까지 보존하므로 버전 번호를 그대로 유지한다. 임시 경로에서 파일 해시·버전별 행 수·스키마를 검증한 뒤에만 새 경로를 활성화한다. 기존 대상이 다르면 덮어쓰지 않으며, 동일한 대상으로 재실행하면 성공 처리한다.

실제 운영 표에 적용할 때는 원본·대상 writer를 모두 정지해야 한다. 아래 명령은 **로컬/NFS 경로용**이다. RustFS URI를 직접 복사하는 도구가 아니다. 로그가 잘렸거나 과거 파일이 VACUUM됐거나 외부 파일·deletion vector가 있으면 중단하므로 별도 이전 절차가 필요하다.

```bash
python data06/migrate_session_feature.py \
  --source /state/split/RUN_ID/feature_history \
  --destination /state/split/RUN_ID/gold_session_feature \
  --writers-stopped --report /state/reports/gold-migration.json
```

`--writers-stopped`는 정지 여부를 자동 제어하는 기능이 아니라 운영자의 확인이다. 실행 중인 표에 사용하지 않는다. 원본과 새 표에 동시에 쓰지 않는다.

## 실제 완료 표 사본 검증

현재 시험에 부하를 추가하지 않도록 `vm167day-582ef7cfc0-caseasap`의 완료된 세션 피처 표 보관본을 로컬에서 이전했다. 활성 VM 경로 이전은 아직 수행하지 않았다.

| 비교 | 원본 | 이전본 | 결과 |
| --- | ---: | ---: | --- |
| 최종 행 수 | 119,444 | 119,444 | 차이 0 (측정 119,424 + 초기 20) |
| 최신 Delta 버전 | 268 | 268 | 동일 |
| 확인한 전체 버전 | 0~268 | 0~268 | 269개 버전의 행 수·스키마·표 ID 동일 |
| 파일 | 2,204 | 2,204 | 모든 파일 크기·SHA-256 동일 |
| 전체 값 비교 버전 | 0, 1, 134, 268 | 동일 | 각 버전의 전체 행 값·스키마 일치 |
| 같은 이전 명령 재실행 | 원본 보존 | 기존 대상 유지 | 멱등 성공 |

원본 해시도 이전 전후 동일하다. 전체 버전의 행 수는 Delta add/remove 로그와 파일 통계로 대조했고, 선정한 4개 버전은 Arrow로 전체 값을 읽어 비교했다.

## ML 버전 검증

ML 소스는 수정하지 않았다. 실제 보관본의 `{"silver_behavior":268,"gold_session_feature":268}`를 변경하지 않은 `ml.retraining.steps.delta_versions`, `run_inputs`에 전달했다. 새 표 이름의 정확한 전체 버전 맵은 통과하고, 구 표 이름·잘못된 버전·누락 표·추가 표는 거부됐다. 감사는 계약 시험용 fixture이며 실제 품질 검사 게시·모델 학습·배포를 수행한 결과는 아니다.

최신 dev 기반 VM 전용 Redis 회귀는 총69개 중68개 통과, #182에서 이미 실제 수행한 6분 휴식1개만 중복 실행을 건너뛰었다. TTL·세션 삭제·온라인 조회·컨슈머 복구·ML 게이트를 포함한다. 상세 로그는 `docs/week3-01-gold-session-feature-20261204`에 있다.

기본 회귀 명령:

```bash
python -m unittest -v tests.test_session_feature_table_migration tests.test_quality_audit_version tests.test_redis_recovery_ready ml.retraining.tests.test_steps
```

초기 로컬 회귀는40개 중30개 통과·전용 Redis10개 건너뜀이었고, 이후 위 VM 전용 Redis에서 관련 기능을 재검증했다. 이전 실패·잘린 로그·기존 대상 충돌·버전 타입 오류의 차단 시험을 포함한다. 로컬 Docker 엔진이 없어 새 이미지 빌드와 새 이름의 Spark 실시간 실행은 이번 검증에 포함하지 않았다.

## 반영 순서와 영향

1. 완료: #182 병합 후 최신 dev에서 별도 변경을 재대조하고 회귀 검증. 별도 PR 검토 뒤 실제 적용.
2. 실제 대상 실행·경로와 보존 버전을 확인하고 writer 정지.
3. 이전 도구 실행, 원본/대상 행 수·버전·파일 해시 대조. 원본 유지.
4. 새 이미지·경로로 writer를 시작해 추가 이벤트와 복구를 검증. 기존 표에 중복 writer를 두지 않는다.
5. 새 표를 검사·학습에 포함할 때 ML 담당에게 새 경로·표 이름·버전 맵·검증 자료를 전달하고 새 감사와 요청을 같은 맵으로 고정한다.

현재 공용 추천 관계표·학습표와 기발행 감사 JSON은 갱신하지 않았다. ML 담당의 향후 읽기 경로/버전 키, 인프라 담당의 새 이미지 배포에 영향이 있다. 실행 중인 성능 시험과 체크포인트에는 적용하지 않았다.
