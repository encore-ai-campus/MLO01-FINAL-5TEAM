# 야간 정리 배포 원본

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../../../srcs/kubernetes/ci-cd/dispatcher/cleanup/kustomization.yaml) |
| 시그니처 | Kustomization |
| 파라미터 | kustomize.config.k8s.io/v1beta1 |
| 호출 | worker.yaml, policy.yaml, access.yaml, cronjob.yaml, launch.py, prune.py |
| 기능 | 실행 스크립트의 해시를 포함한 ConfigMap과 정리 리소스를 렌더링한다. |
