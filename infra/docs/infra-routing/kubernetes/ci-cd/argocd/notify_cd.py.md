# Discord 배포 결과 알림

| 항목 | 내용 |
|---|---|
| 경로 | [notify_cd.py](../../../../../srcs/kubernetes/ci-cd/argocd/notify_cd.py) |
| 시그니처 | def outcomes(plan, events) · `def metadata(path)` · `def audit_rows(path)` · `def payload(env, plan, approval, events, incomplete)` · `def payload.field(label, value)` · `def main()` · `def held_details(events, held, decision)` |
| 파라미터 | `path` · `env` · `plan` · `approval` · `events` · `incomplete` · `label` · `value` · events, held, decision |
| 호출 | outcomes · `Path` · `main` · `sys.exit` · `isinstance` · `json.loads` · `path.read_bytes` · `ValueError` · `path.exists` · `row.get` · `rows.append` · `RESULTS.get` · `STEPS.get` · `approval.get` · `field` · `manual.add` · `plan.get` · `re.fullmatch` · `reasons.add` · `restored.add` · `set` · `sorted` · `started.add` · `suspended.add` · `verified.add` · `fields.append` · `audit_rows` · `metadata` · `payload` · `send` · `str` · `sys.path.insert` · held_details |
| 기능 | 사전 검사 및 보류 사유는 허용한 오류 분류만 표시한다. outcomes 이벤트별 서비스 분류에서 검증과 결과 처리를 분리한다. 허용된 서비스의 결과를 추려 알림에 전달한다. 서비스별 보류·검증·복구 결과와 부분 배포를 구분한다. 배포 계획과 로그에서 서비스 검증, 이전 버전 복구, 수동 확인 대상을 모아서 전송한다. 서비스별 대기와 차단을 구분하고 허용된 사유만 표시한다. |
