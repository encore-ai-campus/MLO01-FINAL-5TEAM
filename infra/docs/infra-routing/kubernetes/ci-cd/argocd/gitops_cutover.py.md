# kubernetes/ci-cd/argocd/gitops_cutover.py

| 항목 | 내용 |
|---|---|
| 경로 | [gitops_cutover.py](../../../../../srcs/kubernetes/ci-cd/argocd/gitops_cutover.py) |
| 시그니처 | `<module>` · `def repository()` · `def registrations()` · `def inventory(snapshot)` · `def blockers(current, target)` · `def conflicts(name, apps, target)` · `def operation(action, target, apps, repo, revision=...)` · `def main()` |
| 파라미터 | `repository`, `audit`, `stage`, `enable`, `--app`, `--repo`, `--revision`, 표준 입력의 Application 목록 |
| 호출 | `release.gitops_preview`, `release.gitops_source`, `release.application_file`, `gitops-main.yaml` |
| 기능 | 비밀값이 없는 저장소 등록 구성과 앱별 수동 전환안을 출력한다. 연결 상태와 비교한 커밋, 동기화 및 상태를 검사해 활성화 패치를 만들며 서버에 적용하지 않는다. |
