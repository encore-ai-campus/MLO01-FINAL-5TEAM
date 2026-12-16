"""Publish daily interest from a pinned Delta snapshot."""
import argparse
import json
from datetime import timedelta, timezone
from uuid import uuid4
from pathlib import Path

from redis_connection import connect_redis
from online_features import _stamp, _time
from online_features.interest import merge_interest
from online_features.interest_storage import store_items, storage_format
from redis_recovery_ready import READY_KEY, run_after_redis_recovery
from libs.features.recommendation_interest import BASE_ITEMS, EXTRA_ITEMS, MIN_VIEWS


def daily_interest(events, cutoff):
    from pyspark.sql import Window, functions as F

    order = (F.col('at').desc(), F.col('partition').desc(), F.col('offset').desc())
    product = Window.partitionBy('user_id', 'product_id')
    user = Window.partitionBy('user_id').orderBy(*order, F.col('product_id').asc())
    session = Window.partitionBy('user_id', 'session_id')
    events = (events.where((F.col('at') >= cutoff - timedelta(days=7)) & (F.col('at') < cutoff)
                           & F.col('user_id').isNotNull())
              .withColumn('last_session_at', F.max('at').over(session)))
    open_id = F.when(F.col('last_session_at') >= cutoff - timedelta(minutes=30), F.col('session_id'))
    portions = (events.where(F.col('product_id').isNotNull() & F.col('event_type').isin('view', 'cart'))
                .withColumn('owner', F.coalesce(open_id, F.lit('')))
                .groupBy('user_id', 'product_id', 'owner')
                .agg(F.count_if(F.col('event_type') == 'view').alias('views'),
                     F.count_if(F.col('event_type') == 'cart').alias('carts'),
                     F.max(F.struct('at', 'partition', 'offset', 'event_type')).alias('last')))
    products = (portions.groupBy('user_id', 'product_id')
                .agg(F.sum('views').alias('views'), F.max('carts').alias('carts'),
                     F.max('last').alias('last'), F.collect_list(F.struct('owner', 'views', 'carts', 'last')).alias('parts'))
                .select('*', 'last.at', 'last.partition', 'last.offset')
                .withColumn('rank', F.row_number().over(user)))
    extra = user.rowsBetween(Window.unboundedPreceding, Window.currentRow)
    return (products.withColumn('eligible', (F.col('rank') > BASE_ITEMS) & ((F.col('views') >= MIN_VIEWS) | (F.col('carts') > 0)))
            .withColumn('extra_rank', F.count_if('eligible').over(extra))
            .where((F.col('rank') <= BASE_ITEMS) | (F.col('eligible') & (F.col('extra_rank') <= EXTRA_ITEMS)))
            .groupBy('user_id').agg(F.sort_array(F.collect_list(F.struct(
                'rank', 'product_id', 'parts'))).alias('items')))


def read_events(spark, delta_path, delta_version, run_id):
    from pyspark.sql import functions as F

    data = spark.read.format('delta').option('versionAsOf', delta_version).load(delta_path)
    if 'judge_result' in data.columns:
        run, status, passed = 'replay_run_id', 'judge_result', 'passed'
        time, partition, offset = 'event_time_utc', 'behavior_partition', 'behavior_offset'
    else:
        run, status, passed = 'run_id', 'status', 'accepted'
        time, partition, offset = 'event_time', 'origin_partition', 'origin_offset'
    session_id = F.col('session_id') if 'session_id' in data.columns else F.lit(None).cast('string')
    return (data.where((F.col(run) == run_id) & (F.col(status) == passed)
                       & ~F.col('source').isin('loadtest', 'load_test'))
            .select('user_id', 'product_id', 'event_type', F.to_timestamp(time).alias('at'),
                    F.col(partition).alias('partition'), F.col(offset).alias('offset'), session_id.alias('session_id')))


PUBLISH = """
local previous = redis.call('HGET', KEYS[1], '_as_of')
if previous and previous >= ARGV[1] then return 0 end
local at = redis.call('HGET', KEYS[3], 'replay_time_utc')
if not at then return redis.error_reply('Replay clock is missing') end
if ARGV[2] ~= '' then at = ARGV[2] end
redis.call('HSET', KEYS[2], '_as_of', ARGV[1], '_available_at', at)
if previous then redis.call('RENAME', KEYS[1], KEYS[4]) end
redis.call('RENAME', KEYS[2], KEYS[1])
redis.call('PERSIST', KEYS[1])
return 1
"""


def _bounded_mget(redis, keys):
    return [v for group in _chunks(keys, 48) for v in redis.mget(group)]


def _chunks(values, size=500):
    from itertools import islice
    iterator = iter(values)
    while True:
        batch = list(islice(iterator, size))
        if not batch:
            return
        yield batch


def prune_generations(redis, definition_version, generations):
    """Keep the same slots, with bounded read/write batches under the publisher lock."""
    version = str(definition_version)
    retained = set(g for g in generations if g)
    for keys in _chunks(redis.scan_iter(match='rec:feat:user:*:interest7d', count=128)):
        values = _bounded_mget(redis, keys)
        with redis.pipeline(transaction=False) as pipe:
            for key, raw in zip(keys, values, strict=True):
                versions = json.loads(raw or '{}')
                if version not in versions:
                    continue
                slots = versions[version]
                kept = {g: slots[g] for g in slots if g in retained}
                if kept != slots:
                    versions[version] = kept
                    pipe.set(key, json.dumps(versions, separators=(',', ':')), keepttl=True)
            pipe.execute()


def publish(redis, rows, *, cutoff, definition_version, run_id, recovery_metadata=None, selected_storage=None, commit=None):
    """Normal daily/Airflow publication: verify current readiness before ANY write.

    Wait before consuming rows, which may be a one-pass Spark iterator. A Redis
    error during staging is propagated so Airflow can rebuild a fresh iterator;
    never retry an already-consumed iterator inside the connection guard.
    """
    run_after_redis_recovery(redis, lambda: None, replay_run_id=run_id)
    return _publish(redis, rows, cutoff=cutoff, definition_version=definition_version,
                    run_id=run_id, recovery_metadata=recovery_metadata, selected_storage=selected_storage,
                    commit=commit)


def publish_for_recovery(redis, rows, *, cutoff, definition_version, run_id,
                         writers_stopped=False, recovery_metadata=None, selected_storage=None):
    """Only initial seeding/rebuild, BEFORE verification; not a normal daily job."""
    if writers_stopped is not True:
        raise ValueError('Stop all writers before bootstrap/recovery publication')
    if int(redis.connection_pool.connection_kwargs.get('db', 0)) != 0:
        raise ValueError('Replay bootstrap/recovery publication is restricted to DB0')
    if redis.exists(READY_KEY):
        raise ValueError('Invalidate the readiness marker before rebuilding interest')
    return _publish(redis, rows, cutoff=cutoff, definition_version=definition_version,
                    run_id=run_id, recovery_metadata=recovery_metadata, selected_storage=selected_storage)


def _publish(redis, rows, *, cutoff, definition_version, run_id, recovery_metadata=None, selected_storage=None,
             commit=None):
    selected_storage = storage_format(selected_storage)
    if cutoff != cutoff.replace(hour=0, minute=0, second=0, microsecond=0):
        raise ValueError('Interest cutoff must be a UTC day boundary')
    key = f'rec:feat:interest:v{definition_version}'
    as_of = _stamp(cutoff)
    previous, generation = redis.hmget(key, '_as_of', '_generation')
    preceding = redis.hget(key + ':previous', '_generation')
    if previous and previous >= as_of:
        return False
    if selected_storage == 'legacy':
        # Switching a writer alone cannot make existing compressed generations
        # readable to an older web deployment, including time-travel reads.
        for user_key in redis.scan_iter(match='rec:feat:user:*:interest7d', count=128):
            slots = json.loads(redis.get(user_key) or '{}').get(str(definition_version), {})
            if any(not isinstance(items, list) for items in slots.values()):
                raise ValueError('Convert existing interest slots to legacy before enabling the legacy writer')
    if recovery_metadata:
        if (_time(recovery_metadata['cutoff']) != _time(as_of) or recovery_metadata['replay_run_id'] != run_id
                or str(recovery_metadata['definition_version']) != str(definition_version)):
            raise ValueError('Interest recovery metadata does not match the requested snapshot')
        if _time(recovery_metadata['available_at']) > _time(redis.hget(f'rec:clock:{run_id}', 'replay_time_utc')):
            raise ValueError('Cannot restore an unpublished interest snapshot')
    new_generation = recovery_metadata['generation'] if recovery_metadata else uuid4().hex
    staging = f'{key}:staging:{new_generation}'
    prune_generations(redis, definition_version, (generation, preceding))
    try:
        with redis.pipeline(transaction=True) as pipe:
            pipe.hset(staging, '_generation', new_generation).expire(staging, 3600).execute()
        with redis.pipeline(transaction=False) as pipe:
            for batch in _chunks(rows):
                user_keys = [f'rec:feat:user:{row.user_id}:interest7d' for row in batch]
                previous_values = _bounded_mget(redis, user_keys)
                for row, user_key, raw in zip(batch, user_keys, previous_values, strict=True):
                    items = []
                    for item in row.items:
                        portions, total = {}, None
                        for part in item.parts:
                            at = part.last.at
                            at = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).isoformat(timespec='microseconds')
                            contribution = {'views': part.views, 'carted': part.carts > 0,
                                            'event_type': part.last.event_type, 'event_time_utc': at,
                                            'order': [at, part.last.partition, str(part.last.offset)]}
                            portions[part.owner] = contribution
                            total = merge_interest(total, contribution)
                        items.append({'product_id': str(item.product_id),
                                      **{k: v for k, v in total.items() if k != 'order'}, 'portions': portions})
                    # The per-user key keeps the published slots readable while the next
                    # snapshot is staged. The shared pointer only advances after all writes.
                    versions = json.loads(raw or '{}')
                    slots = versions.get(str(definition_version), {})
                    versions[str(definition_version)] = {stamp: slots[stamp] for stamp in ((generation, preceding) if commit else (generation,))
                                                         if stamp in slots}
                    versions[str(definition_version)][new_generation] = store_items(items, selected_storage)
                    pipe.set(user_key, json.dumps(versions, separators=(',', ':')), ex=8 * 86400)
                pipe.execute()
        keys = (key, staging, f'rec:clock:{run_id}', key + ':previous')
        available_at = recovery_metadata['available_at'] if recovery_metadata else ''
        if commit is not None:
            return bool(commit(redis, keys, as_of, available_at))
        return bool(redis.eval(PUBLISH, 4, *keys, as_of, available_at))
    finally:
        redis.delete(staging)


def main():
    from stream import spark_session

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--redis-url')
    parser.add_argument('--refined-delta', required=True)
    parser.add_argument('--delta-version', required=True, type=int)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--definition-version', required=True)
    parser.add_argument('--cutoff', required=True, type=_time)
    parser.add_argument('--snapshot-manifest', type=Path,
                        help='Save the pinned input and original publication metadata for Redis recovery')
    args = parser.parse_args()
    spark = spark_session('daily-interest')
    try:
        events = read_events(spark, args.refined_delta, args.delta_version, args.run_id)
        rows = daily_interest(events, args.cutoff).toLocalIterator()
        with connect_redis(args.redis_url, decode_responses=True, socket_timeout=5, db=0) as client:
            previous = (json.loads(args.snapshot_manifest.read_text(encoding='utf-8'))
                        if args.snapshot_manifest and args.snapshot_manifest.exists() else None)
            published = publish(client, rows, cutoff=args.cutoff,
                                definition_version=args.definition_version, run_id=args.run_id)
            if args.snapshot_manifest:
                if not published:
                    raise ValueError('Cannot infer the original input version from an already published Redis snapshot')
                pointer = client.hgetall(f'rec:feat:interest:v{args.definition_version}')
                args.snapshot_manifest.write_text(json.dumps({
                    'replay_run_id': args.run_id, 'definition_version': args.definition_version,
                    'delta_path': args.refined_delta, 'delta_version': args.delta_version,
                    'cutoff': _stamp(args.cutoff), 'available_at': pointer['_available_at'],
                    'generation': pointer['_generation'], 'seed_input': False,
                    'previous': {k: v for k, v in previous.items() if k != 'previous'} if previous else None,
                }, indent=2), encoding='utf-8')
            print(json.dumps({'published': published}))
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
