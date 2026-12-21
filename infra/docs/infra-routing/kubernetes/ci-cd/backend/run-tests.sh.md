# kubernetes/ci-cd/backend/run-tests.sh

| 항목 | 내용 |
|---|---|
| 경로 | [run-tests.sh](../../../../../srcs/kubernetes/ci-cd/backend/run-tests.sh) |
| 시그니처 | `run-tests.sh` |
| 파라미터 | `$suite` |
| 호출 | `set` · `sh` |
| 기능 | 로컬 데이터와 루프백 HTTP로 인증, 추천 입력·순위, 모델 갱신, 과부하, 장애 대응, 지표와 부하 결과 집계를 검증한다. 임시 PostgreSQL에서는 전환 예측, 피드백, 쿠폰 재시도와 중복 발급 방지를 검사한다. |
