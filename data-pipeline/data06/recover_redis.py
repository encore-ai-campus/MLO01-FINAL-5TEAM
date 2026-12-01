"""Restore isolated Redis state at a fully committed refined Kafka boundary."""
import argparse
import json
import re
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4

from pyspark.sql import Window, functions as F

from bootstrap_redis import seed_users
from redis_connection import connect_redis
from redis_contract import batch_values, replace_values, user_key, utc_string
from refined import next_user_state, redis_message_key, action_table, apply_redis_pipeline, REDIS_APPLY
from recent_actions import ACTION_TYPES, ConversionRequests, apply_list_event, restore_session_lists
from stream import spark_session


def restore_serving_keys(client, run_id, seeds, events, ttl):
    """Replay the bounded prefix through the live writer, without publishing requests."""
    from types import SimpleNamespace

    # Writers and replay are stopped. Discard incomplete serving state before rebuilding.
    for pattern in ('feat:session:*', 'feat:current_session:*', 'feat:user:*:purchased',
                    'feat:user:*:interest_day:*'):
        for key in client.scan_iter(match=pattern, count=500):
            client.delete(key)
    replace_values(client, run_id, {user_key(run_id, user): state for user, state in seeds.items()})
    restore_session_lists(client, run_id, seeds, ttl)
    for user, state in seeds.items():
        if state.get('purchases'):
            client.hset(f'feat:user:{user}:purchased', mapping={
                'items': json.dumps({product: utc_string(datetime.fromtimestamp(at, timezone.utc))
                                     for product, at in state['purchases'].items()}),
                'last_positions': '{}'})
    # This object supplies the live writer's TTL without sending recovery actions to Kafka.
    requests = SimpleNamespace(ttl=ttl, publish=lambda *args: False)
    apply = client.register_script(REDIS_APPLY)
    count = 0
    for event in events:
        applied, _ = apply_redis_pipeline(client, apply, run_id, [event], lambda *args: None, requests=requests)
        count += applied
    return count


def delta_committed_offsets(root, topic):
    checkpoint = root / 'delta-checkpoint'
    committed = max(int(path.name) for path in (checkpoint / 'commits').iterdir() if path.name.isdecimal())
    lines = (checkpoint / 'offsets' / str(committed)).read_text().splitlines()
    if len(lines) != 3 or lines[0] != 'v1':
        raise ValueError('Unexpected Delta checkpoint format or source count')
    return json.loads(lines[2]).get(topic, {})


def regenerate_prediction_requests(events, run_id, completed_offsets, requests):
    """Replay complete session prefixes, emitting only actions past completed offsets."""
    session = None
    actions = []
    purchased = False
    published = 0
    for row in events:
        if row.session_id != session:
            session = row.session_id
            actions = []
            purchased = False
        actions = apply_list_event(actions, row)
        if (not purchased and row.event_type in ACTION_TYPES
                and row.refined_offset >= completed_offsets[str(row.refined_partition)]):
            published += int(requests.publish(run_id, row, session, actions))
        purchased |= row.event_type == 'purchase'
    return published


def restore_current_sessions(client, run_id, users, positions, ttl):
    prefix = 'feat:current_session:'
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
    observed = delta_committed_offsets(root, args.refined_topic)
    if set(boundary) != set(observed):
        raise ValueError('RECOVERY_BOUNDARY_PARTITIONS_MISMATCH')
    if any(observed.get(partition, -1) < offset for partition, offset in boundary.items()):
        raise ValueError('DELTA_BEHIND_RECOVERY_BOUNDARY')
    if args.behavior_boundary:
        behavior = json.loads(args.behavior_boundary)
        behavior_observed = delta_committed_offsets(root, args.behavior_topic)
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
    users = {key: dict(value) for key, value in seeds.items()}
    positions = {}
    ordered = bounded.where("status IN ('accepted', 'late', 'duplicate')").orderBy('origin_partition', 'origin_offset')
    for row in ordered.toLocalIterator():
        key = redis_message_key(row)
        positions[key] = row
        if row.status != 'accepted':
            continue
        previous = users.get(key, {})
        if previous and previous['origin_partition'] not in (None, row.origin_partition):
            raise ValueError('User changed partitions across the recovery boundary')
        users[key] = next_user_state(previous, row)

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
            history.toLocalIterator(), args.run_id, completed, ConversionRequests(args))

    # Publishers and Redis workers must be paused for this local replacement.
    with connect_redis(args.redis_url, decode_responses=True, socket_timeout=10) as client:
        ttl = args.session_safety_ttl_seconds or 300
        restore_serving_keys(client, args.run_id, seeds,
                             accepted.orderBy('origin_partition', 'origin_offset').toLocalIterator(), ttl)
        restore_session_lists(client, args.run_id, users, ttl)
        restore_current_sessions(client, args.run_id, users, positions, ttl)
        values = {user_key(args.run_id, user): state for user, state in users.items()}
        if args.batch_history:
            values.update(batch_values(spark, args.run_id, args.batch_history, args.replay_time))
        replace_values(client, args.run_id, values)

    receipt = {'run_id': args.run_id, 'refined_topic': args.refined_topic, 'generation': uuid4().hex,
               'boundary': boundary, 'restart_offsets': restart_offsets, 'delta_committed_offsets': observed,
               'restored_user_keys': len(users), 'restored_batch_keys': len(values) - len(users),
               'prediction_requests_republished': prediction_requests,
               'restored_current_session_keys': len(positions)}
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
    cli.add_argument('--replay-time')
    cli.add_argument('--session-safety-ttl-seconds', type=int, help='Rebuild 19-2 lists when restoring Redis')
    cli.add_argument('--prediction-topic')
    cli.add_argument('--prediction-completed-offsets', help='Last completed Redis batch end offsets, exclusive')
    cli.add_argument('--prediction-input-calculator')
    cli.add_argument('--prediction-input-version')
    cli.add_argument('--replay-prediction-permille', type=int, default=100)
    cli.add_argument('--kafka', default='kafka:9092')
    args = cli.parse_args()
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
