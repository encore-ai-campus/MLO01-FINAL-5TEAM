# Discord CI 요약

| 항목 | 내용 |
|---|---|
| 경로 | [notify_ci.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/notify_ci.py) |
| 시그니처 | `def merged_pr(sha)` · `def failure_mentions(env, sha)` · `def payload(env, plan)` · `def payload.field(title, value)` · `def send(url, card)` |
| 파라미터 | 빌드 환경과 변경 계획, CI_DISCORD_TEST_FAILURE_CONTACT_ID, CI_DISCORD_GITHUB_USER_MAP, Jenkins Secret text |
| 호출 | 통합 CI 종료 단계, GitHub의 커밋별 PR 조회 API, Discord 웹훅 |
| 기능 | 변경 파일과 검사 대상, 통과 단계, 커밋과 대조한 게시 태그, 배포 후보 상태를 요약한다. 검사 실패 시 등록된 담당자와 확인된 PR 작성자만 멘션한다. 통과·게시 목록이 비면 빈 목록으로 처리한다. 오류 시 단계와 오류 유형 또는 HTTP 상태 코드만 기록한다. |
