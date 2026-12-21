# Jenkins CI 변경 계획 전용 에이전트

| 항목 | 내용 |
|---|---|
| 경로 | [plan-ledger-agent.yaml](../../../../../srcs/kubernetes/ci-cd/dispatcher/plan-ledger-agent.yaml) |
| 시그니처 | `Pod` |
| 파라미터 | `v1` · `serviceAccountName=jenkins-agent` · `jnlp` · `python` · `HOME` · `/var/lib/team5-success` · `readOnly=true` |
| 호출 | `jenkins/inbound-agent:jdk21` · `python:3.12-bookworm` · `team5-ci-success` |
| 기능 | 변경 계획을 만들 때 Python 컨테이너만 CI 성공 기록과 미게시 목록을 읽는다. 서비스 계정 토큰 자동 마운트를 끈다. |
