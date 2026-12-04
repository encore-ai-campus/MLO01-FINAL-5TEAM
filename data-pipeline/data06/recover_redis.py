"""Restore isolated Redis state at a fully committed refined Kafka boundary."""
import argparse
import json
import re
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4

from pyspark.sql import Window, functions as F

from bootstrap_redis import seed_users, materialize_seed, assigned_seed_events
from redis_connection import connect_redis
from redis_contract import batch_values, replace_values, user_key, utc_string, parse_time, publish_batch_values
from refined import next_user_state, redis_message_key, action_table, apply_redis_pipeline, REDIS_APPLY
from recent_actions import ACTION_TYPES, ConversionRequests, apply_list_event, restore_session_lists, actions_from_history
from online_features.daily_interest import daily_interest, read_events, publish_for_recovery
from stream import spark_session
from checkpoint_paths import selected_checkpoint, checkpoint_child, checkpoint_names, checkpoint_text
from user_state_storage import load_user_state
from session_lifecycle import session_safety_ttl


def pinned_interest_rows(spark, manifest, run_id):
    if manifest['replay_run_id'] != run_id:
        raise ValueError('Interest snapshot belongs to another replay')
    if manifest.get('seed_input'):
        source = assigned_seed_events(spark.read.format('delta').option('versionAsOf', manifest['delta_version'])
                                      .load(manifest['delta_path']))
        source = source.select(F.col('user_id').cast('string').alias('user_id'),
            F.col('product_id').cast('string').alias('product_id'), 'event_type',
            F.col('event_time').alias('at'), F.lit(-1).alias('partition'),
            F.col('seed_order').alias('offset'), 'session_id')
    else:
        source = read_events(spark, manifest['delta_path'], manifest['delta_version'], run_id)
    return daily_interest(source, parse_time(manifest['cutoff'])).collect()


def restore_interest_snapshots(client, run_id, interest, current_rows, previous_rows=None):
    key = f"rec:feat:interest:v{interest['definition_version']}"
    client.delete(key, key + ':previous')
    for name in client.scan_iter(match='rec:feat:user:*:interest7d'):
        client.delete(name)
    if previous_rows is not None:
        previous = interest['previous']
        publish_for_recovery(client, previous_rows, cutoff=parse_time(previous['cutoff']),
                definition_version=previous['definition_version'], run_id=run_id,
                recovery_metadata=previous, writers_stopped=True)
    publish_for_recovery(client, current_rows, cutoff=parse_time(interest['cutoff']),
            definition_version=interest['definition_version'], run_id=run_id,
            recovery_metadata=interest, writers_stopped=True)


def restore_serving_keys(client, run_id, seeds, events, ttl, replay_time=None):
    """Replay the bounded prefix through the live writer, without publishing requests."""
    from types import SimpleNamespace
    from redis_recovery_ready import READY_KEY

    client.delete(READY_KEY)  # A partial rebuild must never retain a ready receipt.

    # Writers and replay are stopped. Discard incomplete serving state before rebuilding.
    for pattern in ('rec:feat:session:*', 'rec:feat:current_session:*', 'rec:feat:user:*:purchased',
                    'rec:feat:user:*:interest_day:*', 'rec:feat:browser:*:purchased'):
        for key in client.scan_iter(match=pattern, count=500):
            client.delete(key)
    replace_values(client, run_id, {user_key(run_id, user): state for user, state in seeds.items()})
    if seeds:
        cutoff = parse_time(replay_time) if replay_time else max(parse_time(s['event_time']) for s in seeds.values())
        materialize_seed(client, run_id, seeds, cutoff, ttl)
        replace_values(client, run_id, {user_key(run_id, user): state for user, state in seeds.items()})
    # This object supplies the live writer's TTL without sending recovery actions to Kafka.
    requests = SimpleNamespace(ttl=ttl, publish=lambda *args: False)
    apply = client.register_script(REDIS_APPLY)
    count = 0
    for event in events:
        applied, _ = apply_redis_pipeline(client, apply, run_id, [event], lambda *args: None, requests=requests)
        count += applied
    return count


def delta_committed_offsets(root, topic, *, spark=None):
    checkpoint = selected_checkpoint(spark, root, 'delta-checkpoint')
    committed = max(int(name) for name in checkpoint_names(spark, checkpoint_child(checkpoint, 'commits')) if name.isdecimal())
    lines = checkpoint_text(spark, checkpoint_child(checkpoint_child(checkpoint, 'offsets'), str(committed))).splitlines()
    if len(lines) != 3 or lines[0] != 'v1':
        raise ValueError('Unexpected Delta checkpoint format or source count')
    return json.loads(lines[2]).get(topic, {})


def regenerate_prediction_requests(events, run_id, completed_offsets, requests, seeds=None):
    """Replay complete session prefixes, emitting only actions past completed offsets."""
    session = None
    actions = []
    purchased = False
    published = 0
    for row in events:
        if row.session_id != session:
            session = row.session_id
            initial = next((state for state in (seeds or {}).values()
                            if state['features']['session_start_event_id'] == session), None)
            actions = actions_from_history(initial['history'], session) if initial else []
            purchased = initial['session_purchased'] if initial else False
        actions = apply_list_event(actions, row)
        if (not purchased and row.event_type in ACTION_TYPES
                and row.refined_offset >= completed_offsets[str(row.refined_partition)]):
            published += int(requests.publish(run_id, row, session, actions))
        purchased |= row.event_type == 'purchase'
    return published


def restore_current_sessions(client, run_id, users, positions, ttl):
    prefix = 'rec:feat:current_session:'
    stale = []
    for name in client.scan_iter(match=prefix + '*'):
        processed = client.hget(name, 'processed_position')
        if processed and processed.startswith(run_id + ':'):
            stale.append(name)
    with client.pipeline() as pipe:
        for name in stale:
            pipe.delete(name)
        for key, event in positions.items():
            state = users.get(key)
            position = f'{run_id}:{event.origin_partition}:{event.origin_offset}'
            value = {'processed_position': position}
            if state and state['origin_offset'] is not None:
                value.update(session_id=state['features']['session_start_event_id'],
                             last_accepted_at=state['event_time'],
                             purchased=int(state['session_purchased']),
                             feature_revision=f"{run_id}:{state['origin_partition']}:{state['origin_offset']}")
            pipe.hset(prefix + key, mapping=value)
            pipe.expire(prefix + key, ttl)
        pipe.execute()


def restore(spark, args, root):
    boundary = json.loads(args.boundary)
    if (not isinstance(boundary, dict) or not boundary or
            any(not key.isdecimal() or type(value) is not int or value < 0 for key, value in boundary.items())):
        raise ValueError('Provide a map of partition IDs to exclusive Kafka end offsets')
    observed = delta_committed_offsets(root, args.refined_topic, spark=spark)
    if set(boundary) != set(observed):
        raise ValueError('RECOVERY_BOUNDARY_PARTITIONS_MISMATCH')
    if any(observed.get(partition, -1) < offset for partition, offset in boundary.items()):
        raise ValueError('DELTA_BEHIND_RECOVERY_BOUNDARY')
    if args.behavior_boundary:
        behavior = json.loads(args.behavior_boundary)
        behavior_observed = delta_committed_offsets(root, args.behavior_topic, spark=spark)
        if (set(behavior) != set(behavior_observed) or any(
                type(value) is not int or not 0 <= value <= behavior_observed[partition]
                for partition, value in behavior.items())):
            raise ValueError('DELTA_BEHIND_BEHAVIOR_RECOVERY_BOUNDARY')
    cutoffs = spark.createDataFrame([(int(partition), end) for partition, end in boundary.items()],
                                    'refined_partition int, boundary long')
    events = spark.read.format('delta').load(str(action_table(root, 'refined')))
    bounded = (events.join(F.broadcast(cutoffs), 'refined_partition')
               .where(F.col('refined_offset') < F.col('boundary')))
    outside_behavior = {}
    if args.behavior_boundary:
        limits = spark.createDataFrame([(int(partition), end) for partition, end in behavior.items()],
                                       'origin_partition int, behavior_end long')
        with_limits = bounded.join(F.broadcast(limits), 'origin_partition')
        outside_behavior = {str(row.refined_partition): row.offset for row in (
            with_limits.where(F.col('origin_offset') >= F.col('behavior_end')).groupBy('refined_partition')
            .agg(F.min('refined_offset').alias('offset')).collect())}
        bounded = with_limits.where(F.col('origin_offset') < F.col('behavior_end')).drop('behavior_end')
    by_origin = Window.partitionBy('origin_partition', 'origin_offset').orderBy('refined_offset')
    bounded = bounded.withColumn('_copy', F.row_number().over(by_origin)).where('_copy = 1').drop('_copy')
    last_batches = bounded.groupBy('refined_partition').agg(F.max('decision_batch').alias('decision_batch'))
    tail = bounded.join(last_batches, ['refined_partition', 'decision_batch'])
    restart_offsets = {**boundary, **{str(row.refined_partition): row.restart
                       for row in tail.groupBy('refined_partition').agg(F.min('refined_offset').alias('restart')).collect()}}
    for partition, offset in outside_behavior.items():
        restart_offsets[partition] = min(restart_offsets[partition], offset)
    accepted = bounded.where("status = 'accepted'")
    seeds = {str(key): value for key, value in seed_users(spark, root).items()}
    positions = {}
    ordered = bounded.where("status IN ('accepted', 'late', 'duplicate')").orderBy('origin_partition', 'origin_offset')
    for row in ordered.toLocalIterator():
        key = redis_message_key(row)
        positions[key] = row

    prediction_requests = 0
    if args.prediction_topic:
        completed = json.loads(args.prediction_completed_offsets)
        if set(completed) != set(boundary) or any(
                type(value) is not int or not 0 <= value <= boundary[partition]
                for partition, value in completed.items()):
            raise ValueError('Invalid completed Redis offsets for prediction recovery')
        # Keep the prefix even for earlier actions and sessions that have already closed.
        history = (accepted.where(F.col('session_id').isNotNull())
                   .orderBy('session_id', 'origin_partition', 'origin_offset'))
        prediction_requests = regenerate_prediction_requests(
            history.toLocalIterator(), args.run_id, completed, ConversionRequests(args), seeds)

    # Read pinned batch inputs before destructive replacement. A missing or bad
    # manifest must fail while the existing Redis state is still intact.
    manifest_path = getattr(args, 'interest_manifest', None) or root / 'interest-publication.json'
    interest = json.loads(Path(manifest_path).read_text(encoding='utf-8')) if Path(manifest_path).exists() else None
    interest_rows = None
    previous_interest_rows = None
    if interest:
        interest_rows = pinned_interest_rows(spark, interest, args.run_id)
        if interest.get('previous'):
            previous_interest_rows = pinned_interest_rows(spark, interest['previous'], args.run_id)
    elif getattr(args, 'interest_manifest', None):
        raise ValueError('Interest publication manifest is missing')
    batch_manifest_path = getattr(args, 'batch_manifest', None) or root / 'batch-publication.json'
    batch_manifest = (json.loads(Path(batch_manifest_path).read_text(encoding='utf-8'))
                      if Path(batch_manifest_path).exists() else None)
    if batch_manifest:
        if (batch_manifest['run_id'] != args.run_id or
            str(batch_manifest['definition_version']) != str(getattr(args, 'feature_definition_version', '1'))):
            raise ValueError('Batch snapshot belongs to another run or definition')
        batches = batch_values(spark, args.run_id, batch_manifest['delta_path'],
                               batch_manifest['selected_at'], batch_manifest['delta_version'])
    elif getattr(args, 'batch_manifest', None):
        raise ValueError('Batch publication manifest is missing')
    else:
        bootstrap_metadata = root / 'bootstrap-manifest.json'
        if bootstrap_metadata.exists() and json.loads(bootstrap_metadata.read_text(encoding='utf-8')).get('batch_history'):
            raise ValueError('Published bootstrap batch metadata is missing; refuse to select a newer batch')
        batches = batch_values(spark, args.run_id, args.batch_history, args.replay_time) if args.batch_history else {}

    # Publishers and Redis workers must be paused for this local replacement.
    with connect_redis(args.redis_url, decode_responses=True, socket_timeout=10, db=0) as client:
        ttl = session_safety_ttl(args)
        if interest and parse_time(interest['available_at']) > parse_time(
                client.hget(f'rec:clock:{args.run_id}', 'replay_time_utc') or args.replay_time):
            raise ValueError('Interest snapshot is not yet available at the restore time')
        bootstrap_manifest = root / 'bootstrap-manifest.json'
        seed_time = (json.loads(bootstrap_manifest.read_text(encoding='utf-8'))['start']
                     if bootstrap_manifest.exists() else getattr(args, 'replay_time', None))
        restore_serving_keys(client, args.run_id, seeds,
                             accepted.orderBy('origin_partition', 'origin_offset').toLocalIterator(), ttl,
                             seed_time)
        # Use the actual live writer's states, including purchase and action sequence
        # fields. Recalculating them with a second state machine loses those fields.
        users = {name.split(':user:', 1)[1]: load_user_state(client.get(name))
                 for name in client.scan_iter(match=f'data06:{args.run_id}:user:*')}
        restore_current_sessions(client, args.run_id, users, positions, ttl)
        values = {user_key(args.run_id, user): state for user, state in users.items()}
        values.update(batches)
        replace_values(client, args.run_id, values)
        from session_lifecycle import applied_boundary, rebuild_index
        rebuild_index(client, args.run_id, users)
        applied_boundary(client, args.run_id, [
            {'origin_partition': event.origin_partition, 'origin_offset': event.origin_offset}
            for event in positions.values()])
        publish_batch_values(client, args.run_id, batches, getattr(args, 'feature_definition_version', '1'))
        if interest:
            restore_interest_snapshots(client, args.run_id, interest, interest_rows, previous_interest_rows)

    receipt = {'run_id': args.run_id, 'refined_topic': args.refined_topic, 'generation': uuid4().hex,
               'boundary': boundary, 'restart_offsets': restart_offsets, 'delta_committed_offsets': observed,
               'restored_user_keys': len(users), 'restored_batch_keys': len(values) - len(users),
               'prediction_requests_republished': prediction_requests,
               'restored_current_session_keys': len(positions)}
    receipt['interest_snapshot_restored'] = bool(interest)
    receipt['batch_snapshot_pinned'] = bool(batch_manifest)
    if args.behavior_boundary:
        receipt['behavior_boundary'] = behavior
    with args.recover_redis.open('x', encoding='utf-8') as output:
        json.dump(receipt, output, indent=2)
    print('REDIS_RECOVERY ' + json.dumps(receipt), flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--recover-redis', type=Path, required=True)
    cli.add_argument('--run-id', required=True)
    cli.add_argument('--refined-topic', required=True)
    cli.add_argument('--boundary', required=True)
    cli.add_argument('--behavior-boundary', help='Exclusive end offsets for the original behavior topic')
    cli.add_argument('--behavior-topic')
    cli.add_argument('--redis-url')
    cli.add_argument('--batch-history', type=Path)
    cli.add_argument('--interest-manifest', type=Path, help='Pinned daily-interest publication metadata')
    cli.add_argument('--batch-manifest', type=Path, help='Original batch Delta version and selection time')
    cli.add_argument('--feature-definition-version', default='1')
    cli.add_argument('--replay-time')
    cli.add_argument('--session-safety-ttl-seconds', type=int, help='Wall-clock safety bound, at least 3600 seconds')
    cli.add_argument('--replay-speed', type=float)
    cli.add_argument('--prediction-topic')
    cli.add_argument('--prediction-completed-offsets', help='Last completed Redis batch end offsets, exclusive')
    cli.add_argument('--prediction-input-calculator')
    cli.add_argument('--prediction-input-version')
    cli.add_argument('--replay-prediction-permille', type=int, default=100)
    cli.add_argument('--kafka', default='kafka:9092')
    args = cli.parse_args()
    try:
        args.session_safety_ttl_seconds = session_safety_ttl(args)
    except ValueError as error:
        cli.error(str(error))
    if not re.fullmatch(r'[a-z0-9-]+', args.run_id) or args.recover_redis.exists():
        cli.error('Use a lowercase run ID and a new recovery receipt file')
    if args.batch_history and not args.replay_time:
        cli.error('Batch history requires the replay time')
    if args.session_safety_ttl_seconds is not None and args.session_safety_ttl_seconds < 1:
        cli.error('Session safety TTL must be positive')
    if bool(args.behavior_topic) != bool(args.behavior_boundary):
        cli.error('Provide the behavior topic and boundary together')
    if args.prediction_topic and (not all((args.prediction_completed_offsets, args.prediction_input_calculator,
                                          args.prediction_input_version, args.session_safety_ttl_seconds,
                                          args.behavior_boundary))
                                  or args.prediction_topic in (args.behavior_topic, args.refined_topic)
                                  or not 0 <= args.replay_prediction_permille <= 1000):
        cli.error('Prediction recovery requires both boundaries, completed offsets, a distinct topic, calculator and version')
    root = Path('/state') / 'split' / args.run_id
    spark = spark_session('data-redis-restore')
    try:
        restore(spark, args, root)
    finally:
        spark.stop()
