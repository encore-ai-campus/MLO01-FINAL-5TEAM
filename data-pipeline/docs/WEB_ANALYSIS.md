# 화면 행동 분석과 탈퇴 처리

## 분석 집계
실시간 행동 발행과 Redis 반영은 그대로 유지한다. 별도 일 배치에서 rec_pipeline_reader 권한으로 web.analysis_excluded_users.event_user_id를 먼저 조회한다. PR #297 기준으로 미동의, 시험, 삭제 요청, 탈퇴, 개인정보 설정 누락 계정이 포함된다. 뷰 조회가 실패하면 새 집계를 게시하지 않는다. 현재 뷰에는 존재하지 않는 임의의 web-숫자 ID를 검증할 정보가 없으므로 웹이 인증된 내부 ID만 발행하고 탈퇴 기록을 유지해야 한다.

PGHOST, PGDATABASE, PGUSER=rec_pipeline_reader, PGPASSFILE을 실행 환경에 지정한다. 비밀 값은 명령행에 쓰지 않는다.

```sh
python /opt/data06/web_analysis.py --silver "$LIVE_ROOT/silver_behavior_live" --version "$PINNED_VERSION" --output "$DERIVED_ROOT/web_daily_analysis"
```

하루 마감 후 단일 작성자가 실행한다. UTC 기준으로 전체 기간을 다시 계산해 전용 파생 표를 원자적으로 교체한다. 웹 통과 행동 중 내부 사용자 ID가 유효하고 제외 뷰에 없는 행만 센다. 실시간·재생·부하 시험 입력과 집계를 분리한다. 다른 웹 분석·학습 작업은 같은 eligible_web 필터를 적용한 뒤 읽도록 연결해야 한다. 검사 실패 시 이전 결과도 최신 기준으로 간주하지 않는다.

## 탈퇴 처리
제외 뷰는 사유를 구분하지 않는다. 별도 승인된 탈퇴 확정 ID 목록이 있어야 한다. 원본 계정 테이블에 대한 파이프라인 권한은 추가하지 않는다. 미동의·시험 계정은 삭제 목록으로 사용하지 않는다.

1. 재유입을 막고 대상 표의 작성 작업과 조율한다. 현재 버전과 대상 수를 먼저 기록한다.
2. 별도 유지보수 창에 purge_confirmed_withdrawals를 표별로 호출한다. 제외 뷰와 대조 후 웹 데이터만 Delta DELETE하고 잔여 행 0을 확인한다. 실행별 bronze_behavior_live, silver_behavior_live, feedback_raw, logs 및 웹 입력이 섞인 이전 행동 표가 대상이다. 형식 1·2 웹 피드백은 feedback_raw에 저장된다. 구형 logs의 입력 검사는 web을 거절하므로 기존 web 행이 있는 경우에만 삭제된다. 두 표 모두 source=web과 탈퇴 확정 ID가 일치하는 행만 삭제하며 replay·human_demo·load_test 행은 유지한다. 일부 표만 성공하면 같은 목록으로 재시도한다.
3. 과거 파생 표와 학습 입력은 삭제 전 버전을 다시 쓰지 않도록 재생성한다. gold_session_feature는 source가 없어 삭제 전 확보한 실행 ID와 행동 위치로 영향 세션을 식별한 뒤 비로그인 이력이 섞인 세션까지 재계산한다. 이 작업은 별도 운영 절차다.
4. 새 버전으로 분석을 재집계한다. Delta DELETE는 최신 스냅샷에서 제외한다. 과거 파일과 백업은 보존 정책 및 복원 시 재삭제 절차를 별도로 적용한다. 즉시 VACUUM하지 않는다.

## 검증 범위
로컬 PostgreSQL 18의 가상 계정과 Spark·Delta 임시 표로 검증했다. 공용 뷰·권한, 운영 일 배치 연결, 과거 파생 자료 정리, 전체 저장소 T-SEC-03 검사는 별도 확인이 필요하다.
