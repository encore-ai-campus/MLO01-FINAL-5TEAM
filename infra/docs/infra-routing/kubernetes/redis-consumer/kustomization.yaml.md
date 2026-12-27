# Redis 컨슈머와 복구 구성

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/redis-consumer/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | resources, configMapGenerator, generatorOptions.annotations |
| 호출 | deployment.yaml, recovery-watcher.yaml, recovery-db0-cronjob.yaml, verify-saved-restart.py, recover-lost-db0.py, submit-recovery.py |
| 기능 | Redis 컨슈머와 복구 구성을 렌더링한다. 생성 ConfigMap에 Prune=false와 IgnoreExtraneous를 지정해 이전 리비전을 보존한다. |
