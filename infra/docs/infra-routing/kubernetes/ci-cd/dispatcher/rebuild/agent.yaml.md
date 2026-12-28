# 재빌드 기록 조회 파드

| 항목 | 내용 |
|---|---|
| 경로 | [agent.yaml](../../../../../../srcs/kubernetes/ci-cd/dispatcher/rebuild/agent.yaml) |
| 시그니처 | `v1 Pod` |
| 파라미터 | team5-ci-success, jenkins-agent |
| 호출 | jnlp, python |
| 기능 | 성공 소스를 선택하는 Python 컨테이너에 CI 성공 볼륨을 읽기 전용으로 연결한다. |
