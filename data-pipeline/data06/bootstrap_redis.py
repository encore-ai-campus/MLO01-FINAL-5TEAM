"""Seed the streaming Redis schema from events strictly before replay starts."""
import argparse
import json
import re
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from pyspark.sql import Window, functions as F

from redis_connection import connect_redis
from redis_contract import batch_values, parse_time, replace_values, run_prefix, user_key, utc_string
from refined import next_user_state
from stream import spark_session
from event_schema import legacy_event_columns
from recent_actions import actions_from_history, restore_session_lists
from session_lifecycle import session_safety_ttl
from checkpoint_paths import checkpoint_location, checkpoint_child, checkpoint_exists
from online_features.daily_interest import daily_interest, publish_for_recovery


def assigned_seed_events(source):
    """Use the same >30-minute boundary and deterministic first-event session ID."""
    order = Window.partitionBy('user_id').orderBy('event_time', 'source', 'event_seq')
    previous = F.lag('event_time').over(order)
    source = source.withColumn('_new', F.when(previous.isNull() |
        (F.col('event_time') > previous + F.expr('INTERVAL 30 MINUTES')), 1).otherwise(0))
    source = source.withColumn('_session', F.sum('_new').over(order.rowsBetween(Window.unboundedPreceding, 0)))
    visit = Window.partitionBy('user_id', '_session').orderBy('event_time', 'source', 'event_seq')
    return (source.withColumn('session_id', F.first('event_id').over(visit))
            .withColumn('seed_order', F.row_number().over(order).cast('long')).drop('_new', '_session'))


def seed_users(spark, root):
    path = root / 'bootstrap_history'
    if not path.exists():
        return {}
    events = spark.read.format('delta').load(str(path))
    users = {}
    events = assigned_seed_events(events)
    for row in events.orderBy('user_id', 'event_time', 'source', 'event_seq').toLocalIterator():
        event = SimpleNamespace(event_id=row.event_id, event_time=utc_string(row.event_time),
                                event_type=row.event_type, product_id=row.product_id, source=row.source,
                                user_id=str(row.user_id), session_id=row.session_id,
                                event_seq=row.event_seq, origin_partition=None, origin_offset=None,
                                refined_offset=None)
        key = str(row.user_id)
        state = next_user_state(users.get(key, {}), event)
        state['session_purchased'] = any(r['event_type'] == 'purchase' and
            r['session_start_event_id'] == row.session_id for r in state['history'])
        actions = actions_from_history(state['history'], row.session_id)
        state['recent_action_seq'] = actions[-1]['seq'] if actions else 0
        users[key] = state
    return users


def materialize_seed(client, run_id, users, at, ttl):
    """Seed serving keys without inventing a pre-Kafka processed position."""
    from datetime import datetime, timezone
    active = {}
    for key, state in users.items():
        state['purchases'] = {p: timestamp for p, timestamp in state['purchases'].items()
                              if (at - timedelta(days=30)).timestamp() < timestamp <= at.timestamp()}
        state['features']['purchased_product_ids_30d'] = sorted(map(int, state['purchases']))
        if parse_time(state['event_time']) >= at - timedelta(minutes=30):
            state['available_at'] = utc_string(at)
            active[key] = state
        if state['purchases']:
            client.hset(f'rec:feat:user:{key}:purchased', mapping={
                'items': json.dumps({p: utc_string(datetime.fromtimestamp(t, timezone.utc))
                                     for p, t in state['purchases'].items()}), 'last_positions': '{}'})
            client.expire(f'rec:feat:user:{key}:purchased', 30 * 86400)
    restore_session_lists(client, run_id, active, ttl)
    for key, state in active.items():
        pointer = f'rec:feat:current_session:{key}'
        client.hset(pointer, mapping={'session_id': state['features']['session_start_event_id'],
            'last_accepted_at': state['event_time'], 'purchased': int(state['session_purchased']),
            'feature_revision': ''})
        client.expire(pointer, ttl)
    return len(active)


def publish_seed_interest(spark, client, root, run_id, at, version):
    from delta.tables import DeltaTable
    source = assigned_seed_events(spark.read.format('delta').load(str(root / 'bootstrap_history')))
    events = source.select(F.col('user_id').cast('string').alias('user_id'),
        F.col('product_id').cast('string').alias('product_id'), 'event_type',
        F.col('event_time').alias('at'), F.lit(-1).alias('partition'), F.col('seed_order').alias('offset'), 'session_id')
    cutoff = at.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = daily_interest(events, cutoff).toLocalIterator()
    if not publish_for_recovery(client, rows, cutoff=cutoff, definition_version=version,
                                run_id=run_id, writers_stopped=True):
        raise ValueError('Bootstrap interest snapshot already exists')
    pointer = client.hgetall(f'rec:feat:interest:v{version}')
    manifest = {'replay_run_id': run_id, 'definition_version': str(version), 'cutoff': utc_string(cutoff),
        'available_at': pointer['_available_at'], 'generation': pointer['_generation'],
        'delta_path': str(root / 'bootstrap_history'),
        'delta_version': int(DeltaTable.forPath(spark, str(root / 'bootstrap_history')).history(1).first().version),
        'seed_input': True}
    (root / 'interest-publication.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    return manifest


def bootstrap(spark, args, root):
    path = root / 'bootstrap_history'
    if any((root / name / 'commits').exists() or
           checkpoint_exists(spark, checkpoint_child(checkpoint_location(root, name), 'commits')) for name in (
            'redis-checkpoint', 'decision-checkpoint', 'decision-spark-checkpoint')):
        raise ValueError('Bootstrap must run before the replay workers')
    source = legacy_event_columns(spark.read.parquet(*args.bootstrap_input))
    replay_time = utc_string(args.start)
    seed = (source.where(F.col('event_time') < F.to_timestamp(F.lit(replay_time)))
            .select('event_id', 'event_time', 'source', 'event_seq', 'user_id', 'product_id', 'event_type'))
    # Keep the immutable seed alongside the run so Redis recovery can apply the same prefix.
    with connect_redis(args.redis_url, decode_responses=True, socket_timeout=10, db=0) as client:
        if next(client.scan_iter(match=run_prefix(args.run_id) + '*'), None) is not None:
            raise ValueError('Bootstrap requires an empty Redis namespace')
        from reco.replay_status import prepare_replay_namespace
        from redis_recovery_ready import READY_KEY
        client.delete(READY_KEY)  # Initial state is unready until the pinned check passes.
        prepare_replay_namespace(client, args.run_id)
        seed.write.format('delta').mode('errorifexists').save(str(path))
        users = seed_users(spark, root)
        clock = client.hget(f'rec:clock:{args.run_id}', 'replay_time_utc')
        if clock and parse_time(clock) != args.start:
            raise ValueError('Pause the replay clock at the bootstrap start')
        client.hset(f'rec:clock:{args.run_id}', 'replay_time_utc', replay_time)
        materialize_seed(client, args.run_id, users, args.start,
                         session_safety_ttl(args))
        values = {user_key(args.run_id, user): state for user, state in users.items()}
        batch_manifest = None
        if args.batch_history:
            from delta.tables import DeltaTable
            batch_version = int(DeltaTable.forPath(spark, str(args.batch_history)).history(1).first().version)
            values.update(batch_values(spark, args.run_id, args.batch_history, replay_time, batch_version))
            batch_manifest = {'run_id': args.run_id, 'delta_path': str(args.batch_history),
                'delta_version': batch_version, 'selected_at': replay_time,
                'definition_version': getattr(args, 'feature_definition_version', '1')}
        replace_values(client, args.run_id, values, require_empty=True)
        from session_lifecycle import rebuild_index
        rebuild_index(client, args.run_id, users)
        publish_seed_interest(spark, client, root, args.run_id, args.start,
                              getattr(args, 'feature_definition_version', '1'))
        from redis_contract import publish_batch_values
        publish_batch_values(client, args.run_id, values, getattr(args, 'feature_definition_version', '1'))
        if batch_manifest:
            (root / 'batch-publication.json').write_text(json.dumps(batch_manifest, indent=2), encoding='utf-8')
        (root / 'bootstrap-manifest.json').write_text(json.dumps({
            'run_id': args.run_id, 'start': replay_time,
            'feature_definition_version': getattr(args, 'feature_definition_version', '1'),
            'batch_history': str(args.batch_history) if args.batch_history else None,
        }, indent=2), encoding='utf-8')
    print(f'BOOTSTRAP_REDIS users={len(users)} batch_keys={len(values) - len(users)}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bootstrap-input', nargs='+', required=True)
    parser.add_argument('--start', type=parse_time, required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--redis-url')
    parser.add_argument('--batch-history', type=Path)
    parser.add_argument('--session-safety-ttl-seconds', type=int)
    parser.add_argument('--replay-speed', type=float)
    parser.add_argument('--feature-definition-version', default='1')
    args = parser.parse_args()
    try:
        args.session_safety_ttl_seconds = session_safety_ttl(args)
    except ValueError as error:
        parser.error(str(error))
    if not re.fullmatch(r'[a-z0-9-]+', args.run_id) or args.start.utcoffset() is None:
        parser.error('Provide a lowercase run ID and a timezone-aware replay start')
    spark = spark_session('data-redis-bootstrap')
    try:
        bootstrap(spark, args, Path('/state') / 'split' / args.run_id)
    finally:
        spark.stop()
