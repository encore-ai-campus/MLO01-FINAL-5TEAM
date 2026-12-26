# Argo CD 동기화

| 항목 | 내용 |
|---|---|
| 경로 | [deploy-image.sh](../../../../../srcs/kubernetes/ci-cd/argocd/deploy-image.sh) |
| 시그니처 | `deploy-image.sh --release <candidate>` · `deploy-image.sh::sync_stream` · `remote()` · `wait_idle()` · `stream_target()` · `stream_check()` · `sync_stream()` · `sync_app()` · `checkpoint()` · `release()` |
| 파라미터 | CD_GITOPS_ENABLED · CD_RECORD · `$1` · `$2` · `$@` · CD 자격 증명 |
| 호출 | `stream_check` · `checkpoint pre-sync` · `rollout.py` · `remote` · `argocd app sync` · `checkpoint drain` |
| 기능 | GitOps 모드의 후보는 rollout.py로 전달하며 직접 앱 패치와 단일 이미지 동기화를 차단한다. 기존 Spark 배포는 원본 패치 뒤 동기화 직전에 checkpoint pre-sync로 실행 상태를 재확인한다. 배포 기준 상태를 모두 기록한 뒤 워커 작업의 완료를 기다리고 동기화를 시작한다. |
