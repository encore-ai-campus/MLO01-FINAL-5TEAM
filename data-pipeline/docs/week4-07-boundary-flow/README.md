# Replay boundary modes (PM decision, 2026-12-09 11:42)

This replaces the unshipped "resume only after three batch results" contract.
Daily batches now run alongside replay. Neither continuous mode nor an operator
resume requires daily batch result files.

## Options

| Mode | Arguments | Behavior |
| --- | --- | --- |
| Existing manual mode | `--interactive` | Stop at each day boundary; stdin `resume` continues |
| PM rehearsal control | `--remote-control` | Stop and publish the acknowledged boundary; a Redis operator command continues |
| Long replay | `--no-day-pause` | Record every boundary and continue with status `replaying` |

The new options default to false. Equivalent environment settings are
`DATA06_REPLAY_REMOTE_CONTROL=1` and `DATA06_REPLAY_NO_DAY_PAUSE=1`. Do not enable
both. Remote control does not use stdin and cannot be combined with
`--interactive`. New modes require Kafka output, a replay run ID and existing
Redis/Sentinel configuration (DB 0). Keep speed and input sample fixed per run.

### Launch speed (PM data02 update, 2026-12-09 11:57)

Use `bash scripts/start_rehearsal.sh` or `bash scripts/start_long_replay.sh`.
Both read `DATA06_REPLAY_SPEED` once at startup (default 10 when unset).
`DATA06_DECISION_ID_RETENTION_SECONDS` defaults to 10800 and is explicitly passed
to the replay process. The same replay-policy guard validates both settings
before opening any source or connecting to Kafka. The retention must match the
decision worker; do not increase it just to bypass the speed guard.

```sh
DATA06_REPLAY_SPEED=10 bash scripts/start_rehearsal.sh
DATA06_REPLAY_SPEED=15 bash scripts/start_long_replay.sh
```

The launcher sets the mode's conflicting option to zero. An empty, zero,
nonfinite or policy-incompatible speed fails before the replay process starts.
Input path/sample and run ID are unchanged by the speed setting. The full-user
run still uses the full-user input; speed does not resample it. Select 15 only
after the 12/11 simultaneous-batch backlog check passes, otherwise choose 10.
These are argument/configuration checks, not evidence that 15x meets capacity.

Examples below assume a pipeline image/release containing `reco/replay_resume.py`
and `reco/replay_boundaries.py` and the existing production Python paths and
Sentinel secrets. They are launch templates, not a claim that this release has
already been deployed. The older Job YAML does not supply the replay run ID or
Redis clock setup: its existing Kafka arguments alone are insufficient.

```sh
# 12/10: the operator can immediately resume after the cutoff is recorded.
python3 -u -m reco.replay_parquet /input/events.parquet \
  --kafka-bootstrap "$KAFKA_BOOTSTRAP_SERVERS" --kafka-topic "$ACTION_TOPIC" \
  --kafka-user-key --kafka-in-flight 256 --speed 10 \
  --replay-run-id "$RUN_ID" --remote-control

# Long run: use the same arguments, replacing --remote-control with --no-day-pause.
```

For a PM resume, run in the same producer container (or a container with the same
pipeline release and Redis/Sentinel configuration):

```sh
python3 -m reco.replay_resume --run-id "$RUN_ID" \
  --boundary-time-utc 2019-11-02T00:00:00Z
```

The operator explicitly supplies the expected UTC boundary. The CLI reads the
current boundary identity/positions, creates a stable UUID request, and uses
`HSETNX`. It does not need any batch results. It returns `published` or
`already_published` while waiting. After the run has already continued, another
command is rejected as not waiting; it does not resume the next boundary.

From the control plane, after selecting the actual replay Pod:

```sh
kubectl -n default get pods -l app=event-replay
# Set REPLAY_POD to the exact running Pod name returned above.
kubectl -n default exec "$REPLAY_POD" -c producer -- \
  python3 -m reco.replay_resume --run-id "$RUN_ID" \
  --boundary-time-utc 2019-11-02T00:00:00Z
```

No credentials belong in this command. The container must inherit existing
`DATA06_REDIS_SENTINELS`, `DATA06_REDIS_SENTINEL_MASTER` and associated Secret
values, or `REPLAY_REDIS_CLOCK_URL`. Reusing an image without the two new modules
will fail import/argument checks; build the pipeline Dockerfile or update the
pipeline-only release mount before use.

## Append-only records

Redis DB 0: hash `rec:replay:boundaries:{run_id}`, field = UTC boundary timestamp,
value = JSON. No TTL is applied during the run. Earlier fields are never
overwritten. Repeating the same record is harmless; a conflicting record fails.

Core fields: `schema_version=1`, `replay_run_id`, `boundary_time_utc`,
`boundary_id` (SHA-256 of canonical run/boundary/topic/positions),
`behavior_topic`, `behavior_end_offsets`, `offset_semantics=next_offset_exclusive`,
`record_kind` (`day_boundary` or `final`), `recorded_at_utc`,
`last_emitted_event_time_utc`, `emitted_events_current_process`,
`input_end_reason`, `configured_end_utc`.

Offsets come from successful Kafka delivery callbacks after draining pending
acknowledgements. At startup, partition end offsets establish the baseline for
partitions with no new events; later boundary records do not query a potentially
newer whole-topic end. This is a sent-prefix cutoff, not proof that Delta or
Redis has caught up. Batch workers must wait for consumers to reach that cutoff,
pin their input version, and apply the run/time cutoff to exclude future rows.

At normal input termination a `final` record is written for the midnight after
the last emitted event's day. `input_end_reason` distinguishes source exhaustion,
`end_limit` and `max_events`; a limited test must not be reported as a completed
month. The last event time and configured end remain explicit. A terminal record
does not advance the replay clock to a future midnight or certify day coverage.
Errors/operator stop do not publish a successful final record.

Continuous mode does not set `batch_wait` and skips the old six-second boundary
delay. Acknowledgement draining and recording still take finite I/O time; this
is not a zero-latency or throughput guarantee.

## PM control records and restart scope

PM commands: `rec:replay:resume:{run_id}` hash, field `boundary_id`.
Receipts: `rec:replay:resume_ack:{run_id}`, same field. The signal contains
`schema_version`, `command=resume_at_boundary`, `request_id`, all five boundary
identity fields and `issued_at_utc`. There is no `results` field. The old
`resume_after_daily_batch` message is rejected rather than silently reinterpreted.

The PM wait mode stores `rec:replay:resume_checkpoint:{run_id}`. A receiver
restart at a saved waiting boundary can finish an accepted command without
another logical acceptance and skips pre-boundary source rows. Arbitrary
mid-day source-cursor recovery is not implemented. That mode fails closed
instead of silently replaying the month. The continuous option is not an
arbitrary-crash resume feature. Do not configure automatic from-beginning Job
retries as though this were a durable per-event source checkpoint.

## Local verification

Install the optional `tests/requirements-replay-resume.txt` in a test environment.
It is not a production dependency change. The tests use real tiny Parquet,
fakeredis with Lua, deterministic idle-time advancement, a test Kafka producer,
and subprocess termination/restart. They do not claim real team Kafka, Sentinel
failover, production image build, full-month replay, or performance measurements.

```sh
python -m unittest tests.test_replay_boundaries tests.test_replay_resume \
  tests.test_replay_parquet -v
```

## Verified VM deployment

The code release was actually applied on 2026-12-09. See [VM_DEPLOYMENT.md](VM_DEPLOYMENT.md). Four workers and four Spark executors match all 40 runtime files; 18 VM smoke tests passed. Existing replay/run state and other 49 Deployments were preserved. New full replay and actual daily-batch integration were not started.

## Startup guard follow-up

Reused execution IDs and incomplete direct CLI clock settings now fail before source emission. Valid saved remote-boundary recovery remains supported. See [START_GUARDS.md](START_GUARDS.md).
