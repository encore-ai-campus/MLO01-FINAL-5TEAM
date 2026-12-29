# 7주 데이터 04 · 재학습 자료 내보내기

FORMAT_ONLY_329는 구조 검수용이다. 학습·배포에 사용하지 않는다. verification.json의 hour는 기존 75분 시험 중 첫 1시간을 대조한 결과다. 예시 목록은 이 구간의 시각, 상품, 행동 유형과 요청 연결을 이용했다. 사용자·세션·가격·정답·관심 공개 시각·감사 등은 모의 값이다. 마감 세 곳에 같은 표본을 썼다. separate_historical_checks는 별도 장기 재생의 보관 감사 사본과 정답 파일 대조 결과다. 두 실행을 합치지 않았다.

## 실행 준비

저장소 루트와 data-pipeline을 PYTHONPATH에 추가한다. ML 실행 환경과 boto3, pyarrow가 필요하다. 로컬 형식 시험은 python data-pipeline/scripts/verify_retraining_export.py 로 실행한다.
실제 작업은 UTC 12월 1일 00시 경계 일 배치 성공 후 실행한다. 실행별 원천 디렉터리의 sources.json은 sources.example.json 형식으로 준비한다. files의 키는 내보낼 상대 경로, path는 원천 디렉터리 기준 실제 상대 경로다. sha256은 확정한 원본 해시다. 컷별 audit_uri와 audit_sha256은 객체 저장소에 게시한 학습 감사 경로와 해시를 쓴다. interest_batches에는 확인된 공개 시각만 시간순으로 넣는다. 원천 정답·스냅샷·추천 검토 자료를 이 명령이 새로 생성하지 않는다.

```sh
export ML_RETRAINING_OUTPUT_ROOT=/opt/airflow/shared/retraining
python -m data06.export_retraining --source "$SOURCE_DIR" --destination "$ML_RETRAINING_OUTPUT_ROOT/exports" --replay "$REPLAY_RUN_ID" --until 2019-11-27T12:00:00Z
```

00·06·12시 마감을 한 번에 내보낸다. 부분 마감을 시험할 때는 별도 목적지를 쓴다. 완료된 목록을 변경하거나 기존 파일을 덮어쓰지 않는다. 동일 입력 재시도는 가능하다. 내보내기 경로는 동일 파일시스템 내 하드링크를 지원해야 한다. 모든 원천 파일과 data.json 검증 뒤 data.json.sha256을 마지막으로 게시한다. ML의 policy.json과 _ml은 수정하지 않는다. 공유 경로 권한, 원천 고정 목록 생성, 실자료 전 마감 검증과 DAG 호출은 별도 확인이 필요하다.
