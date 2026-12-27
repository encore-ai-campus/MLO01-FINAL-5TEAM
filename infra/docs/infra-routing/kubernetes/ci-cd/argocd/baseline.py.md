# CD 최초 이미지 기준 확인

| 항목 | 내용 |
|---|---|
| 경로 | [baseline.py](../../../../../srcs/kubernetes/ci-cd/argocd/baseline.py) |
| 시그니처 | `def main.main_ref()` · `def verify(target, row, revision)` · `def inventory(ci_root, revision, head)` · `def initialize(ci_root, cd_root, mode, build, head, main_ref)` · `def main(mode)` |
| 파라미터 | target, row, revision, ci_root, cd_root, mode, build, head, main_ref, BASELINE_CD |
| 호출 | ci.fetch_gitops · recovery.select · gitops_main.check_app · rollout.inspect_deploy · rollout.inspect_app · pending_cd.digest · success.update |
| 기능 | 배포 기준 초기화 시 ConfigMap 참조 검사를 유지하고 이미지 비교 결과만 사용한다. CI, GitOps 및 실제 이미지 일치 대상을 미리 보여주고 검토 해시가 같을 때만 기존 CD PVC를 최초 초기화한다. |
