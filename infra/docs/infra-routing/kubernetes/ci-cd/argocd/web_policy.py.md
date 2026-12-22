# 웹 탐색 및 화면 모드 검사

| 항목 | 내용 |
|---|---|
| 경로 | [web_policy.py](../../../../../srcs/kubernetes/ci-cd/argocd/web_policy.py) |
| 시그니처 | `<module>` · `def mode_errors(app, values)` |
| 파라미터 | 앱 이름과 실제 적용될 환경변수 |
| 호출 | config/check.py와 argocd/gitops_cutover.py에서 호출 |
| 기능 | 두 앱의 탐색 값은 0 또는 1이어야 하며 Django는 auto 또는 live를 사용한다. 탐색이 켜지면 Django는 auto만 허용한다. |
