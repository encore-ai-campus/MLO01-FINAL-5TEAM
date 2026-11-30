# 추천 관계표 PostgreSQL 적재와 배치 조회

ML은 48번의 버전별 원본과 검증 기준을 전달한다. 서빙 담당은 팀 개발 DB의 적재·준비 판정·대체 추천을 연결한다. 이 명령은 같은 계약을 격리 DB에서 재현하거나 담당자가 지정한 개발 DB에서 검증할 때 사용한다.

## 적재와 시각

팀 `dev`의 이벤트 SQLite와 같은 이름의 `.manifest.json`을 준비한다. 저장소의 `data-pipeline/`에서 다음 명령을 실행한다. 예시의 입력·출력 경로는 해당 디렉토리를 기준으로 한다.

```text
python -m reco.team_replay build --events ../events.sqlite --sample team --cutoff 2019-11-01T00:00:00Z --output ../relation-export
```

출력의 `bundle`이 아래 적재 명령의 `--bundle` 값이다. `bundles/<묶음>/manifest.json`, `item_neighbors.csv`, `neighbors.json`과 출력 루트의 `build-<마감 Unix 초>.json`을 함께 보존한다. 적재기는 생성 보고서의 `support.relations`를 실제 CSV 행 수와 대조하고, 표본·마감·자료 명세 해시·이웃 JSON 해시 기반 버전으로 묶음을 식별한다. 팀 내보내기에 없는 이벤트 DB 해시는 추정하지 않는다. 같은 마감으로 다른 내보내기를 실행할 때는 새 출력 폴더를 사용한다.

기존 공식 원본 묶음은 동봉한 `export_report.json` 또는 출력 루트의 `export-relations-<묶음>.json`을 사용한다. 이 형식은 원본 DB 해시·행 수·CSV 해시도 생성 보고서와 대조한다. [테이블 정의](../sql/postgres.sql)의 `rec.item_neighbor`·`rec.recommendation_relation_version`을 준비하고, Python 3.12와 `psycopg[binary]==3.3.9` 환경에 전용 연결의 `REC_POSTGRES_DSN`을 지정한다. 적재 명령은 저장소 루트에서 실행한다.

```text
python -B -m ml.rec_model.load_postgres_relations --bundle <관계표_폴더>
```

| 기록할 시각 | 출처 | 11월 재생용 48번 원본 예시(UTC) |
|---|---|---|
| `train_cutoff_at` · 관계표 학습에 사용한 마지막 행동 | 생성 보고서의 `support.newest_event_ts`. DB 버전 행과 적재 결과에 저장 | 2019-10-31 23:59:56 |
| `data_cutoff_at` · 추출 범위의 끝(미포함) | 명세의 `retriever_snapshots[0].cutoff_ts`와 생성 보고서의 `cutoff`, `support.cutoff_ts`를 대조. 적재 결과에 저장 | 2019-11-01 00:00:00 |

1. 원본과 생성 기록으로 버전을 식별하면 버전 행을 `loading`으로 남긴다. CSV·이웃 JSON의 SHA-256, 전체 행 수와 버전, 최대 24개 기준 상품의 이웃·순위·유사도를 대조한다.
2. 검증을 통과해야 `ready`와 이웃 행을 함께 커밋한다. 새 버전의 적재 검증이 실패하면 이웃 쓰기는 롤백하고 `failed`를 기록한다. 이미 검증한 `ready` 버전은 오류나 상충하는 재시도에도 유지한다. 검증된 동일본은 재사용하고 실패본은 원본을 바로잡은 뒤 재시도한다. 생성 근거가 없어 버전을 검증할 수 없으면 DB 쓰기 전에 중단한다.
3. 조회기는 요청에서 고정한 버전의 이웃을 한 번에 반환한다. 미등록·`loading`·`failed` 버전과 이웃이 없는 상품은 해당 상품의 빈 이웃 목록을 반환한다. DB 접속·쿼리 자체의 오류는 호출자에게 전달한다. API의 대체 추천과 실제 응답은 서빙에서 확인한다.
4. 표준 출력 JSON에는 `data_cutoff_at`, `train_cutoff_at`, 검증 완료 시각 `verified_at`, 검증한 해시·행 수와 표본 조회 결과가 들어간다. 시험 모델 등록의 `--relation-check`에 이 출력을 저장한 파일을 지정한다.

## 로컬에서 다시 확인하기

격리한 PostgreSQL의 `REC_POSTGRES_TEST_DSN`을 사용한다. 시험 계정은 시험용 데이터베이스를 생성할 수 있어야 한다. 테스트마다 별도 DB에서 실제 `rec` 스키마를 만들고 종료 시 삭제한다.

```text
python -B -m unittest discover -s ml/rec_model/tests -p "test_postgres_relation*.py" -v
```

팀 개발 DB에서는 같은 원본의 조회 순서와 지연을 재고, 새 시험 버전의 검증을 실패시켜 직전 정상 버전과 API 대체 동작을 대조한다. 기존 `data_cutoff` 열에 추출 경계만 저장한 시험 표는 이 DDL로 자동 변환되지 않는다. 새 스키마로 적재할 때 실제 마지막 행동을 생성 보고서에서 대조한다.
