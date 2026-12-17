# 03·04 로컬 연결 검증 완료 (2026-12-02)

| 항목 | 로컬 | 근거 |
|---|---|---|
| 03 실제 Soda 결과 → Delta 감사 → S3Mock 객체 게시 → load_audit → run_inputs | O | 정상 학습 허용, 중복 데이터 학습 차단 |
| 03 같은 실행·시도 재게시 | O | 두 경우 각각 Delta 1행, 게시·조회 결과 동일 |
| 03 버전 불일치·버전 누락·다른 스냅샷 | O | 정상/실패 각각 3요청 거부 |
| 03 실제 학습 요청의 delta_versions 연결 | O | behavior_clean 우선, action_table 호환. 모호하면 명시적 버전 요구 |
| 04 실제 12월 표본 전체 보정 | O | 1,345,144행, 10·11월 참조 기존상품 1,231,028행, 참조 없는 상품 114,116행 |
| 04 참조 대비 카테고리 차이 | O | 0행 |
| 04 이벤트 ID·행 수 보존 | O | 양방향 exceptAll 차이 0, 행 수 동일 |
| 회귀 시험 | O | 버전 계약 1개·재학습 게이트 14개 통과 |

12월 데이터는 공용 사용자 2% 표본이다. 12월 전체 원본 또는 전체 사용자 시험으로 부르지 않는다. 모델 학습·선택·성능 평가는 하지 않고 데이터 보정만 검증했다. 참조는 기존 10·11월 2% 표본으로 만든 고정 파일이며, 12월 데이터는 참조 생성에 사용하지 않았다. unknown 대상은 category_id/category_code를 NULL로 남기고 공용 피처 코드가 unknown으로 읽는다. 원본 Parquet는 변경하지 않았다.

실행 소스: data-pipeline/data09/verify_quality_training_december.py. 실제 Spark 4.2.0·Delta 4.4.1·Soda 이미지와 adobe/s3mock:4.9.0을 사용했다. 검증은 실제 publish_audit/load_audit/run_inputs를 호출한다. Airflow 스케줄러나 모델 fitting은 실행하지 않는다.
재현 마운트: /team=저장소, /samples=공용 2% Parquet, /reference=기존 04 참조 폴더, /results=새 빈 결과 폴더, /sdk=boto3 런타임. PYTHONPATH=/team:/team/data-pipeline:/team/data-pipeline/data09:/team/data-pipeline/data06:/sdk. S3Mock 네트워크 이름 data0304-s3, 9090포트. 실행 컨테이너에 로컬 S3Mock용 `AWS_ACCESS_KEY_ID`와 `AWS_SECRET_ACCESS_KEY`를 환경변수로 주입한다. 이 설정은 `verify_pm141_followups.py`에도 필요하다. python /team/data-pipeline/data09/verify_quality_training_december.py 로 실행한다.

팀 환경에서 남은 것: 실제 Airflow 작업 상태·알림 채널, 팀 객체 저장소 및 API 통합, 공식 품질 기준·정지 예산 판정, ML 파일 수신 확인. 01 성능 개선은 별도이다. 03·04의 이번 요청 범위에서 추가 로컬 연결 시험은 남지 않았다.
