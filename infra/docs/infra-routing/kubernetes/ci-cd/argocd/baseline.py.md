# CD 최초 이미지 기준 확인

| 항목 | 내용 |
|---|---|
| 경로 | [baseline.py](../../../../../srcs/kubernetes/ci-cd/argocd/baseline.py) |
| 시그니처 | `def ancestor(commit, head)` · `def live_image(name, revision, head)` · `def ci_relation(published, live)` · `def web_inventory(ci_root, revision, head)` · `def main.main_ref()` · `def verify(target, row, revision)` · `def inventory(ci_root, revision, head)` · `def initialize(ci_root, cd_root, mode, build, head, main_ref)` · `def main(mode)` |
| 파라미터 | target, row, revision, ci_root, cd_root, mode, build, head, main_ref, BASELINE_CD |
| 호출 | rollout.rendered_images · success.observed · git rev-parse · git merge-base · ci.fetch_gitops · recovery.select · gitops_main.check_app · rollout.inspect_deploy · rollout.inspect_app · pending_cd.digest · success.update · manual_sync.reconcile, pending_cd.dev |
| 기능 | web-preview는 보호된 GitOps main의 프론트·백엔드 두 서비스에 한해 실제 컨테이너 digest, 이미지 커밋과 dev 이력을 대조한다. web-검토값을 재입력하면 두 건을 함께 기록하고 비교된 CI의 선후 관계를 남긴다. 일반 모드에서도 ConfigMap 참조 검사를 유지하고 이미지 비교 결과만 사용한다. CI, GitOps 및 실제 이미지 일치 대상을 미리 보여주고 검토 해시가 같을 때만 기존 CD PVC를 최초 초기화한다. 수동 반영 대조는 현재 dev와 읽기 전용 CI 기록을 확인하고 별도 검토 절차로 분기한다. |
