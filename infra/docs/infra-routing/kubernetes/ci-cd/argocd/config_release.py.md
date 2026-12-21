# 승인된 GitOps 설정 반영

| 항목 | 내용 |
|---|---|
| 경로 | [config_release.py](../../../../../srcs/kubernetes/ci-cd/argocd/config_release.py) |
| 시그니처 | `def authorize(repo, plan, out, token)` · `def promote(repo, folder, out, token)` · `def promote.locked()` |
| 파라미터 | `repo` · `plan` · `out` · `token` · `folder` |
| 호출 | configmap_recovery.preflight · `(out / 'candidate.json').read_bytes` · `(out / 'config-approved.json').read_bytes` · `(out / 'discord-approval.json').read_bytes` · `Path` · `Path.cwd` · `SystemExit` · `authorize` · `cd.apply` · `cd.audit` · `config_review.applying` · `config_review.review` · `dict` · `discord_approval.approver_ids` · `folder.mkdir` · `json.loads` · `json.loads(os.getenv('CD_RECOVERY_PAIRS', '{}')).get` · `main.git` · `main.pending_cd.dev` · `main.publish` · `main.require` · `os.environ.pop` · `os.getenv` · `policy_checks.approved` · `policy_checks.enforce` · `promote` · `ref.split` · `refs.splitlines` · `sorted` · `str` · `tempfile.TemporaryDirectory` · `type` · `uuid.uuid4` |
| 기능 | 승인된 GitOps 설정을 반영하기 전 기존 ConfigMap 복구를 검사한다. config-approved.json과 최신 브랜치를 검증한다. 서비스 잠금 후 승인 트리를 반영하고 실패하면 공통 복구 절차를 호출한다. |
