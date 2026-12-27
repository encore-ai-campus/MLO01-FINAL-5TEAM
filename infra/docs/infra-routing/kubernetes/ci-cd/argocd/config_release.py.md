# 승인된 GitOps 설정 반영

| 항목 | 내용 |
|---|---|
| 경로 | [config_release.py](../../../../../srcs/kubernetes/ci-cd/argocd/config_release.py) |
| 시그니처 | `def authorize(repo, plan, out, token)` · `def require_recovery(apps, proposal, base)` · `def promote(repo, folder, out, token)` · `def promote.locked()` |
| 파라미터 | `repo` · `plan` · `out` · `token` · `folder` |
| 호출 | main.check_app · `(out / 'candidate.json').read_bytes` · `(out / 'config-approved.json').read_bytes` · `(out / 'discord-approval.json').read_bytes` · `Path` · `Path.cwd` · `SystemExit` · `authorize` · `cd.apply` · `cd.audit` · `config_review.applying` · `config_review.review` · `dict` · `discord_approval.approver_ids` · `folder.mkdir` · `json.loads` · `json.loads(os.getenv('CD_RECOVERY_PAIRS', '{}')).get` · `main.git` · `main.pending_cd.dev` · `main.publish` · `main.require` · `os.environ.pop` · `os.getenv` · `policy_checks.approved` · `policy_checks.enforce` · `promote` · `ref.split` · `refs.splitlines` · `sorted` · `str` · `tempfile.TemporaryDirectory` · `type` · `uuid.uuid4` · configmap_recovery.preflight |
| 기능 | 대상 앱 원본 확인 후 승인된 ConfigMap 복구 검사를 거친다. 설정 승인 후 동일한 계획을 GitOps 게시 함수에 전달한다. 기준 버전은 계획에 기록된 gitops_revision을 사용한다. 승인된 설정의 대상 앱 전체가 올바른 GitOps 원본과 기준 커밋을 따르는지 잠금 전에 확인한다. config-approved.json과 최신 브랜치를 검증한다. 서비스 잠금 후 승인 트리를 반영하고 실패하면 공통 복구 절차를 호출한다. |
| GitOps 전환 | Cloudflare와 MLflow 설정 반영 전에 CD_RECOVERY_PAIRS의 제안 SHA와 복구 기준 SHA를 대조한다. |
