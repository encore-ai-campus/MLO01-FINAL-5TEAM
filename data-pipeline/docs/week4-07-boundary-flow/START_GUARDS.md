# Start checks after PR #250

PM 2026-12-09 12:24 follow-up:

1. If `rec:replay:boundaries:{run_id}` already exists, default/continuous replay rejects startup before reading the source or sending an event. It rechecks under the writer lock before initializing the replay clock. A remote restart is allowed only when a saved waiting-boundary context matches a previously recorded boundary; input/range validation remains mandatory.
2. `--no-day-pause` and `--remote-control` require a valid run ID and explicit Redis URL or complete Sentinel endpoints/master configuration. The direct CLI and `replay_to_kafka()` enforce the same checks before constructing a producer. URL/Sentinel environment configuration is supported. A generic Redis URL alone does not turn legacy clockless replay into a clocked replay.

Local validation: 48 tests passed (8 startup-guard cases plus the prior 40 cases). Tests include default/continuous two launches of the same ID, no second source read or emission, the writer-lock startup race, direct CLI configuration omissions, and valid remote-boundary recovery. Tests do not send production Kafka events.

Original runtime deployment evidence in VM_DEPLOYMENT.md records the earlier 293a40c release. The follow-up was actually deployed as `pipeline-sync-20261209-7ebbe93`; see verification/vm-start-guards.json. Four workers and four Spark executors match all 40 runtime files. VM unit checks: 23 passed, 3 local-only cases skipped; two additional reuse checks passed against actual Redis in an isolated key namespace. Shared clock/recovery state and 136 feature/internal keys were preserved; other 49 Deployments were unchanged. The PM's 14:07 comment confirms a separate 35-event Kafka test of the earlier release. The real common-Redis connection and decision worker reading the new replay clock are still scheduled for the 12/10 first boundary; this patch does not claim those checks are complete.
