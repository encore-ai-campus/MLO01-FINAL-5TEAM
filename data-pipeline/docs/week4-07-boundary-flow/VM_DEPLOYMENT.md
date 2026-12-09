# VM/Kubernetes release verification — 2026-12-09

- PR: #250, runtime source commit `293a40cc244cf0d096f26563b8c6be859ba3738a`.
- Active code release: `pipeline-sync-20261209-293a40c` (immutable ConfigMap).
- The existing image is retained and exact committed source files are mounted read-only. This is a verified code deployment, not a claim that a new container image was built. The Dockerfile changes preserve these files on future rebuilds.
- Updated pipeline workers: feedback-rehearsal-pvc, spark-decision, delta-loader, redis-consumer. Old checkpoint writers were stopped before replacement, preserving run/topic/checkpoint/resource settings.
- All four workers are Ready; all four Spark executors are Running. Each of these eight containers matches all 40 runtime file hashes from the code commit.
- Other 49 Deployments' UIDs/generations unchanged. Redis feature/internal state: 161 keys before and after, zero content changes. Recovery receipt, run configuration and replay clock unchanged.
- Dedicated candidate Job `pipeline-smoke-293a40c`: feedback contract tests 13 + actual Bash launcher tests 5 passed on the VM. The tests used a dedicated NFS temporary directory and did not access production Kafka/Redis. Replay/resume CLI help and 40 file hashes also passed.
- The zero-replica 12/10 standby decision definition now uses this code release and still enables inline metadata. It was not started.
- Next rehearsal/continuous replay Job templates are saved under the controller release directory. They are not submitted Jobs. They remain suspended and require an explicit new-run ConfigMap selection before submission. The previous replay Job remains completed.
- Controller committed source/rollback evidence: `/home/control-plane/pipeline-releases/pipeline-sync-20261209-293a40c/`. Restricted backups and templates preserve existing settings without displaying credentials.
- This verification did not start a new rehearsal or full-November replay, publish control signals to the production run, or measure throughput/end-to-end latency. Actual short replay plus daily-batch integration and the 12/11 speed decision remain separate checks.

The runtime source commit stays `293a40c`; a later PR commit adds only these deployment documents/receipts. See `verification/vm-deployment.json` for the measured results.

## Follow-up release

The 12:24 startup-guard requests are now deployed from code commit `7ebbe93` as `pipeline-sync-20261209-7ebbe93`. See `START_GUARDS.md` and `verification/vm-start-guards.json`. The earlier release/161-key snapshot above is historical; the follow-up snapshot is 136 keys before/after with zero changes. No full replay or new common replay clock was started.
