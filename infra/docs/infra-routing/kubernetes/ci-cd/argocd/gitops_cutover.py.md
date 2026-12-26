# kubernetes/ci-cd/argocd/gitops_cutover.py

| 항목 | 내용 |
|---|---|
| 경로 | [gitops_cutover.py](../../../../../srcs/kubernetes/ci-cd/argocd/gitops_cutover.py) |
| 시그니처 | `def workload_issues(name, before, after)` · `def template_issues(name, before, after)` · `def resources(docs)` · `def environment(container, maps)` · `def web_references(container)` · `def compare(name, live, rendered, *, check_refs=...)` · `def transition(action, current, target, patch, revision, reviewed)` · `<module>` · `def repository()` · `def registrations()` · `def inventory(snapshot)` · `def blockers(current, target)` · `def conflicts(name, apps, target)` · `def operation(action, target, apps, repo, revision=..., reviewed=...)` · `def main()` |
| 파라미터 | name, before, after · container · --check-refs · check_refs · compare · --live · --rendered · pause, review, reconcile, --reviewed · `repository`, `audit`, `stage`, `enable`, `--app`, `--repo`, `--revision`, 표준 입력의 Application 목록 |
| 호출 | workload_issues · template_issues · release.WORKLOADS · release.TEMPLATES · web_references · `web_policy.mode_errors` · compare · environment · resources · `release.gitops_preview`, `release.gitops_source`, `release.application_file`, `gitops-main.yaml` |
| 기능 | 웹 전환 시 ConfigMap의 이름·키·선택 여부와 envFrom 순서를 대조한다. Django·FastAPI의 유효한 모드와 운영값 일치를 모두 확인한다. 워커·스트리밍·MLflow의 준비 수와 실행 설정, 작업 템플릿 세 개의 내용·이미지, Airflow DAG 내용과 시험 마운트를 대조한다. 기존 5개 앱의 이미지, 환경변수, PVC와 Airflow 투영 차이를 검사하고 값 대신 차이가 있는 항목을 보고한다. 백엔드 자동 동기화 중지안과 기존 네 앱의 검토 해시를 생성하고 검토한 고정 커밋의 수동 비교 후 main 전환을 분리한다. 비밀값이 없는 저장소 등록 구성과 앱별 수동 전환안을 출력한다. 연결 상태와 비교한 커밋, 동기화 및 상태를 검사해 활성화 패치를 만들며 서버에 적용하지 않는다. |
