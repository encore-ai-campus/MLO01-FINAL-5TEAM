# kubernetes/ci-cd/config/gitops_check.py

| 항목 | 내용 |
|---|---|
| 경로 | [gitops_check.py](../../../../../srcs/kubernetes/ci-cd/config/gitops_check.py) |
| 시그니처 | `def local_inputs(path)` · `def inventory(root)` · `def bindings(name, rule, pod, policy, maps, actual, external, streams)` · `def validate(root)` · `def main()` |
| 파라미터 | GitOps 루트와 선택적 계획 파일 |
| 호출 | ci.checkout_revision, external_refs.requirements, pinned_inputs.freeze |
| 기능 | 등록한 앱과 보호 정책을 대조하고 Kustomize 결과의 이미지·외부 설정 참조를 검증한다. 검증한 Nginx 설정과 일 배치 입력을 계획에 고정한다. |
