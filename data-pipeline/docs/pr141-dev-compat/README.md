# PR141 개발 환경·Delta 폴더명 추가 리뷰 반영 (2026-12-02)

| 요청 | 수정 | 실제 결과 |
|---|---|---|
| 한국어 Windows 인코딩 | AST 검사의 read_text에 encoding=utf-8 | Windows preferred_encoding=cp949에서 일반 시험3개 통과. Spark/S3 의존3개 skip |
| 정렬 시험의 Delta 의존 제거 | check_row·summarize_checks를 quality_summary.py로 분리, 일 배치에서는 import하여 기존 호출 유지 | Python -S(외부패키지 미로딩)에서 정렬시험2개 통과 |
| 재생 정제 Delta 이름 | writer 및 계약 검증을 silver_behavior로 통일 | 폴더 생성·원본6/정제6/피처3/피드백3행, 재처리 중복0, delta_versions={silver_behavior:2} |

KST Spark 환경에서는 형식 시간대2개를 포함5개 통과, S3 의존1개 skip. 건너뛴 시험을 통과로 집계하지 않는다.
실제 적재는 합성 경계 행동을 writer의 write_action_contract로 다시 흘려 새 실행 출력에 재적재했다. 기존 behavior_clean 폴더를 현행 조회 경로로 사용하지 않는다. 이번 테스트 출력은 recommendation-model/data/pr141-latest-review/replay/fixture96/silver_behavior에 남긴다. 같은 저장소 루트에서 replay의 behavior_clean이 새로 생기지 않음을 검사했다. 실시간 silver_behavior_live는 별도로1행 유지, 재처리 중복0도 검사했다. Kafka 토픽명은 이번 Delta 폴더 변경과 별개다.
기존 임시 계약 시험의 구 출력은 보존/폐기된 과거 기록이며 새로운 실행과 체크포인트로 입력을 재적재한다. 공유 운영 데이터 폴더를 임의로 이동하거나 삭제하지 않았다.
DATA06_ACTION_DELTA_URI를 사용하는 객체 저장소도 동일한 writer가 {루트}/{실행ID}/silver_behavior로 쓴다. 실제 팀 객체 저장소 검증은 별도다.

웹·188 Airflow 코드 수정 없음. 정렬 결과 형식·감사 게시 계약·실제 silver_behavior만 게시하는 범위는 그대로 유지했다.
