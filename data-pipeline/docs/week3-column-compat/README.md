# 3주-데이터-07 구·신 컬럼명 호환 단위 시험

2026-12-01 · 이재원 · Plane #194

재생기와 일 배치 품질 검사가 예전·새 컬럼명을 모두 읽는 자동 회귀 시험을 추가했다. 기존 호환 코드는 그대로 사용했고, 이번에는 운영 로직을 바꾸지 않았다. **5개 시험 통과, 실패·오류·건너뜀 각각 0개**다.

## 비교한 입력

| 형식 | 원본 파일·행 | 행동 시각 | 비고 |
| --- | --- | --- | --- |
| legacy | source·event_seq | event_time | 기존 Parquet |
| renamed | source_file·source_row | event_time | 갱신 공용 Parquet |
| event_time_utc | source_file·source_row | event_time_utc | 정제 표 이름, source에는 replay를 넣음 |
| occurred_at | source_file·source_row | occurred_at | 새 행동 시각 이름, source에는 replay를 넣음 |

같은 입력 8행을 네 형식으로 각각 Parquet에 저장한 뒤 실제로 다시 읽었다. UTC 검사일은 2019-11-17이며, 전날 마지막 1행과 다음 날 첫 1행을 제외한 **6행**이 검사 대상이다. 같은 시각의 원본 행 번호 2→10, 원본 파일명 순서, 정확히 30분과 30분 초과를 포함했다.

## 결과

| 시험 | 결과 |
| --- | --- |
| 재생기 이벤트 ID·시각·파일명·숫자 행 순서 | 네 형식 모두 기대값과 일치, 차이 0건 |
| 순서가 뒤집힌 입력 | 네 형식 모두 같은 위치에서 거부 |
| 같은 원본 위치가 반복된 입력 | 네 형식 모두 같은 위치에서 거부 |
| 정상 품질 검사 | 네 형식 모두 필수 10개·분포 6개 통과, 후속 작업 허용 |
| 날짜 경계·세션 지표 | 네 형식 모두 같은 이벤트 6건, 세션 3개, 세션 길이 p99 1,800초 |
| 검사별 결과 대조 | 검사 ID·측정값·실패 기준·결과·수준 차이 0 |
| Delta 감사 결과 | 실제 저장 후 다시 읽은 16행이 각 실행의 검사 결과와 일치 |
| 오류 입력의 차단 | legacy와 event_time_utc 모두 event_id_unique·event_identity_matches_source에서 차단, 종료 코드 1·후속 작업 불허 |

오류 입력에는 중복 이벤트 ID 1개와 음수 원본 행 번호 1개를 넣었다. 정상 네 실행과 오류 두 실행으로 품질 검사는 총 6회 실행했고, 검사별 Delta 감사 행은 합계 **96행**이다.

검사 대상 이벤트의 순서는 다음과 같다.

```text
2019-Nov.csv.gz:1 → :2 → :10 → :11 → :12 → Z.csv.gz:0
```

## 실행과 증빙

- 코드: data-pipeline/tests/test_column_name_compatibility.py
- 기준 소스: PR #141 커밋 8097ab9 위에 이번 단위 시험을 추가한 작업본. 파일별 SHA-256은 environment.json에 기록했다.
- 환경: Python 3.12.16, Spark 4.2.0, Java 21.0.13, Delta 4.4.1, soda-sparkdf 4.31.0.
- 실제 daily_quality_batch.main()의 읽기·정규화·날짜 필터·Soda 검사·Delta 쓰기를 호출했다. 반복 시험에서 Spark 세션을 재사용하기 위한 생성·종료 호출만 시험에서 바꿨고, 검사 결과를 가짜 값으로 대체하지 않았다.
- 실행 시간은 5개 시험 전체 **128.593초**다. 작은 합성 입력의 회귀 시험 시간이므로 하루치 처리 시간이나 성능 목표 수치로 사용하지 않는다.

팀 Spark·Soda 시험 런타임에서 다음 명령으로 재실행한다. PYTHONPATH에는 data-pipeline, data-pipeline/data06, data-pipeline/data09를 넣는다.

```text
python data-pipeline/tests/test_column_name_compatibility.py
```

COLUMN_COMPAT_OUTPUT 환경 변수에 출력 디렉터리를 지정하면 verification.json이 저장된다. 일반 unittest discovery에서도 실행된다. Spark 또는 Soda가 없으면 품질 시험이 건너뛰어질 수 있으므로, 완료 판정에는 건너뜀 0개인 이번 이미지 실행 결과를 사용한다.

이 디렉터리에 [검증 JSON](verification.json), [코드 체크섬·환경](environment.json), [실행 로그](unit-tests.log), [O/X 체크리스트](CHECKLIST.md)를 포함했다. 시험 코드는 [tests/test_column_name_compatibility.py](../../tests/test_column_name_compatibility.py)에 있다.

## 체크리스트 판정

**#194의 구·신 컬럼명 호환 단위 시험 항목: 로컬 O.** 카드 전체의 객체 저장소 체크포인트·팀 처리량 검증은 별도다. 이번 시험으로 그 항목을 완료 처리하지 않는다.

## PM 댓글

@ducks9372 #194의 구·신 컬럼명 호환 단위 시험을 추가했고 5개 모두 통과했습니다. 재생기에서 네 컬럼 형식의 이벤트 ID·순서 차이는 0건이었고, 품질 검사도 같은 6행을 선택해 필수 10개·분포 6개의 측정값과 판정, Delta 저장 결과가 모두 일치했습니다. 중복 ID·음수 행 번호 입력도 구·신 형식에서 같은 검사로 차단됐습니다. 시험 코드·검증 JSON·로그를 첨부합니다. 해당 세부 항목은 로컬 완료이며, 팀 환경의 체크포인트·처리량 검증은 별도로 남아 있습니다.
