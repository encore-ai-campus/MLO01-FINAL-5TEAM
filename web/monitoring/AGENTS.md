# 웹 모니터링

공통 규칙 `harness/AGENTS.md`와 `harness/context.md`를 먼저 읽는다.

방문 시간 측정과 격리 시험용 준비 상태 검사를 관리한다. 예열은 전용 Kafka와 Redis에서만 수행한다. 실패한 방문을 지연 집계에서 빼지 않는다.

web 디렉터리에서 `python -m unittest monitoring.test_ready_wsgi`와 `node --test tests/home_visit.test.cjs`로 확인한다.
