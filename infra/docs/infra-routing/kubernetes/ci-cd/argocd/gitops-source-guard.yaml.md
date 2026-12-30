# kubernetes/ci-cd/argocd/gitops-source-guard.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [gitops-source-guard.yaml](../../../../../srcs/kubernetes/ci-cd/argocd/gitops-source-guard.yaml) |
| 시그니처 | `ValidatingAdmissionPolicy/team5-gitops-source` · `ValidatingAdmissionPolicyBinding/team5-gitops-source` |
| 파라미터 | argoproj.io/v1alpha1 applications UPDATE, argocd |
| 호출 | ValidatingAdmissionPolicyBinding → team5-gitops-source |
| 기능 | 이미 GitOps로 전환한 앱의 저장소·경로 변경과 dev 회귀를 막는다. 정책 설치는 별도 절차다. |

live-decision도 GitOps 원본 보호 범위에 포함한다.
