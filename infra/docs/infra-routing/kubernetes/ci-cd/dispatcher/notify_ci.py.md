# Discord CI 요약

| 항목 | 내용 |
|---|---|
| 경로 | [notify_ci.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/notify_ci.py) |
| 시그니처 | `def payload(env, plan)` · `def payload.field(title, value)` · `def send(url, card)` |
| 파라미터 | 빌드 환경과 변경 계획, Jenkins Secret text |
| 호출 | 통합 CI 종료 단계에서 HTTPS로 한 번 전송한다. |
| 기능 | 변경 파일과 검사 대상, 통과 단계, 커밋과 대조한 게시 태그, 배포 후보 상태를 멘션 없이 요약한다. |
