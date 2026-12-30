# kubernetes/ci-cd/argocd/gitops-main.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [gitops-main.yaml](../../../../../srcs/kubernetes/ci-cd/argocd/gitops-main.yaml) |
| 시그니처 | `Application/frontend` · `Application/backend` · `Application/replay` · `Application/day-close` · `Application/cloudflared` · `Application/cart-worker` · `Application/conversion-request-worker` · `Application/mlflow` · `Application/airflow` · `Application/redis-consumer` · `Application/spark-nov-full` · `Application/delta` · `Application/feedback-bronze-1216` · `Application/airflow-task-release` |
| 파라미터 | `argoproj.io/v1alpha1` · `argocd` · `spec.source.repoURL` · `targetRevision: main` · `path` · `syncPolicy` · `default` |
| 호출 | `seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps`의 `apps/<서비스>`. spark-nov-full은 apps/spark, feedback-bronze-1216은 apps/feedback을 읽는다. |
| 기능 | 전환용 정의다. Jenkins 직접 동기화와 기존 재정의를 정리한 후 사용한다. 기존 14개 앱과 판정기 정의를 검토한다. GitOps main 반영 전에 승인과 작업 안전 조건을 확인한다. 자동 삭제와 자체 복구는 끈다. 중복 소유 리소스는 동기화를 거부한다. |

live-decision의 GitOps 원본은 apps/live-decision이다. 등록 파일 전체 일괄 적용은 금지한다.
