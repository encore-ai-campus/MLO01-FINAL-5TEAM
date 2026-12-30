# 재생 종료 후 원천 수집 (7주 데이터 04)

## 시작 전

- 같은 재생 ID로 11/01 00시부터 12/01 00시 직전까지 공식 2% 표본의 행동을 보존한다. 11/26 23:50부터만 시작한 기록은 앞 구간이 없다. 다른 실행의 ID를 바꾸지 않는다.
- web/recommendation_api/replay_request_generator.py의 --output-jsonl과 --summary-output을 실행별 공유 경로에 둔다. 예측 발행과 bronze_feedback 적재도 처음부터 켠다. 익명 노출 기록만으로는 원래 요청을 복원하지 못한다.
- 재생 종료 후 월말 처리 완료 문서와 파티션별 원본 범위, 표별 버전, 관심 공개 기록, 표본 manifest, 4개 품질 감사 참조를 준비한다. 실행 계획은 아래와 같은 JSON으로 읽기 전용 마운트한다. 버전·경로와 실행 ID는 실제 게시 기록에서 받아야 한다. 데이터 수집기가 학습 감사 통과를 임의로 생성하지 않는다.

## 일 배치 뒤 호출

ml-train 이미지에 data06/collect_retraining.py, prepare_retraining.py, export_retraining.py, completion_guard.py를 포함한다. 직접 Delta를 읽는 경우 deltalake 1.7.0과 S3 읽기 설정이 필요하다. Delta 리더가 표 기능을 지원하지 않는 경우 동일 버전으로 내보낸 Parquet 단일 파일의 parquet, sha256, version을 uri, version 대신 지정할 수 있다. 이미지 반영과 DAG 등록은 별도 작업이다.

```sh
set -eu
root="${ML_RETRAINING_OUTPUT_ROOT:?}"
python -m data06.prepare_retraining --collect-config "$root/plans/$REPLAY_RUN_ID.json" \
  --source "$root/input" --work "$root/prepared" --destination "$root/exports" --replay "$REPLAY_RUN_ID"
```

12/01 경계 완료·재개를 확인한 뒤 collect_retraining.collect가 임시 경로에 행동, 세션, 추천 요청, 마감별 방문·관측·구매 정답·확정 시각을 만든다. 표본과 관심 배치 파일을 복사하고 ML의 import_truth와 TeamSnapshot을 통과한 뒤 input/<run>을 게시한다. 같은 실행으로 다른 입력을 덮어쓰지 않는다. 이후 기존 #514 경로가 data.json.sha256까지 생성한다. 입력·작업·게시 경로의 여유 공간과 메모리를 사전 확인한다.

## 해석

ordered_view_prefix는 실제 성공한 추천 요청 ID와 행동을 연결해 조회 행동까지의 입력을 시간·원본 파일·행 순으로 재구성한다. 당시 Redis를 읽은 실제 위치와 시각은 측정하지 않는다. 브라우저 구매 목록도 해당 재생의 선행 구매 기록에서 재구성한다. 실측과 구분해 ML 담당자와 후보·피처 일치 여부를 확인한다. 세션 마지막 행동 후 30분 1초를 최초 확정 가능 시각으로 쓰며 실제 배치 게시 시각과 다르다. 미종료·지연 세션은 확정 정답에 넣지 않는다.

input/<run>/collection.json에서 마감별 학습·검증·평가·평가 중 구매 정답 보유 건수를 확인한다. 이 수치는 후보와 대조하기 전의 건수다. ML의 유효 건수 및 100건 기준은 따로 확인한다. 11/27 12시 마감의 평가 범위는 18시부터 다음 날 00시 직전까지다.

## 실행 계획 예시 (경로와 번호는 예시)

```json
{
  "replay_run_id": "example",
  "start": "2019-11-01T00:00:00Z",
  "request_mode": "ordered_view_prefix",
  "completion": "/shared/example/completion.json",
  "responses": "/shared/example/responses.jsonl",
  "summary": "/shared/example/summary.json",
  "interest_batches": "/shared/example/interest_batches.json",
  "sample": "/shared/sample/manifest.json",
  "delta_versions": {
    "silver_behavior": 7,
    "bronze_feedback": 9
  },
  "tables": {
    "silver_behavior": {
      "uri": "s3://bucket/example/silver_behavior",
      "version": 7
    },
    "bronze_feedback": {
      "uri": "s3://bucket/example/bronze_feedback",
      "version": 9
    }
  },
  "audits": {
    "2019-11-27T00:00:00Z": {
      "uri": "s3://bucket/quality/example/00.json",
      "snapshot_id": "snapshot-00",
      "run_id": "train-00",
      "attempt": 1
    },
    "2019-11-27T06:00:00Z": {
      "uri": "s3://bucket/quality/example/06.json",
      "snapshot_id": "snapshot-06",
      "run_id": "train-06",
      "attempt": 1
    },
    "2019-11-27T12:00:00Z": {
      "uri": "s3://bucket/quality/example/12.json",
      "snapshot_id": "snapshot-12",
      "run_id": "train-12",
      "attempt": 1
    },
    "2019-12-01T00:00:00Z": {
      "uri": "s3://bucket/quality/example/month.json",
      "snapshot_id": "snapshot-month",
      "run_id": "example",
      "attempt": 1
    }
  }
}
```

모든 감사는 위 예시의 두 표를 포함해 실행 계획과 정확히 같은 표별 버전을 증명해야 한다. 완료 문서에 추가 표가 있으면 해당 버전도 계획과 감사에 포함한다. 공용 권한은 변경하지 않으며 재생이나 학습을 이 명령이 시작하지 않는다.
