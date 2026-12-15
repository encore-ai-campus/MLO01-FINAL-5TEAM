"""Deterministic, incremental session snapshots for passed action events."""
from bisect import bisect_left
import json
import os
from time import perf_counter
from datetime import timedelta, timezone

from recent_actions import ACTION_TYPES


HISTORY_SCHEMA = """
replay_run_id string, session_id string, feature_version string, feature_revision string,
behavior_partition int, behavior_offset long, event_id string, event_time_utc timestamp, user_id string,
recent_products array<struct<product_id:string,event_time_utc:timestamp,dwell_ms:long>>,
recent_actions array<struct<seq:long,sequence:long,event_id:string,product_id:string,event_type:string,event_time_utc:timestamp>>,
view_count long, cart_count long, repeat_view_count long, category_count int, elapsed_ms long,
category_ids array<string>, price_bands array<struct<category_id:string,band:int>>,
dwell_mean_ms double, dwell_max_ms long, hour_of_day int, day_of_week int,
first_event_time_utc timestamp, seen_product_ids array<string>, dwell_sum_ms long, dwell_count long,
last_event_type string, last_product_id string
"""


def _ms(later, earlier):
    return (later - earlier) // timedelta(milliseconds=1)


def advance(previous, event, version, price_bands, dwell_cap_ms, run_id):
    now = event['event_time_utc']
    first = previous.get('first_event_time_utc', now)
    item, kind = event['product_id'], event['event_type']
    products = [dict(row) for row in previous.get('recent_products', [])]
    seen = set(previous.get('seen_product_ids', []))
    categories = set(previous.get('category_ids', []))
    bands = {(row['category_id'], row['band']) for row in previous.get('price_bands', [])}
    dwell_sum = previous.get('dwell_sum_ms', 0)
    dwell_count = previous.get('dwell_count', 0)
    dwell_max = previous.get('dwell_max_ms')
    views = previous.get('view_count', 0)
    repeats = previous.get('repeat_view_count', 0)
    if previous.get('last_event_type') == 'view':
        dwell = min(dwell_cap_ms, max(0, _ms(now, previous['event_time_utc'])))
        dwell_sum += dwell
        dwell_count += 1
        dwell_max = dwell if dwell_max is None else max(dwell, dwell_max)
        products[0]['dwell_ms'] = dwell
    if kind == 'view':
        views += 1
        repeats += int(item in seen)
        seen.add(item)
        products = ([{'product_id': item, 'event_time_utc': now, 'dwell_ms': None}]
                    + [row for row in products if row['product_id'] != item])[:20]
        category = event['category_id']
        price = event['price']
        if category is not None:
            categories.add(category)
            if price is not None and price > 0 and category in price_bands:
                bands.add((category, bisect_left(price_bands[category], price) + 1))
    actions = [dict(row) for row in previous.get('recent_actions', [])]
    if kind in ACTION_TYPES:
        seq = actions[-1]['seq'] + 1 if actions else 1
        actions = [*actions, {'seq': seq, 'sequence': event['sequence'], 'event_id': event['event_id'],
                              'product_id': item, 'event_type': kind, 'event_time_utc': now}][-5:]
    return {
        **{name: event[name] for name in ('replay_run_id', 'session_id', 'behavior_partition', 'behavior_offset',
                                          'event_id', 'event_time_utc', 'user_id')},
        'feature_version': version,
        'feature_revision': f"{event['replay_run_id'] or run_id}:{event['behavior_partition']}:{event['behavior_offset']}",
        'recent_products': products, 'recent_actions': actions,
        'view_count': views, 'cart_count': previous.get('cart_count', 0) + int(kind == 'cart'),
        'repeat_view_count': repeats, 'category_count': len(categories), 'elapsed_ms': _ms(now, first),
        'category_ids': sorted(categories), 'price_bands': [{'category_id': cat, 'band': band}
                                                         for cat, band in sorted(bands)],
        'dwell_mean_ms': dwell_sum / dwell_count if dwell_count else None, 'dwell_max_ms': dwell_max,
        'hour_of_day': now.hour, 'day_of_week': now.isoweekday(), 'first_event_time_utc': first,
        'seen_product_ids': sorted(seen), 'dwell_sum_ms': dwell_sum, 'dwell_count': dwell_count,
        'last_event_type': kind, 'last_product_id': item,
    }


def history_rows(frame):
    """Finish each bounded action before its SQL execution scope is cleaned up.

    Spark 4.2 lazy toLocalIterator jobs can outlive that scope and stay in
    DAGScheduler.activeQueryToJobs, retaining results and query plans.
    This opt-in path is only for bounded Kafka micro-batches.
    """
    if os.getenv('DATA06_DELTA_BOUNDED_HISTORY_COLLECT', '0') == '0':
        return frame.toLocalIterator()
    if os.getenv('DATA06_DELTA_BOUNDED_HISTORY_COLLECT') != '1':
        raise ValueError('DATA06_DELTA_BOUNDED_HISTORY_COLLECT must be 0 or 1')
    limit = int(os.getenv('DATA06_DELTA_HISTORY_MAX_ROWS', '32000'))
    if limit < 1:
        raise ValueError('DATA06_DELTA_HISTORY_MAX_ROWS must be positive')
    rows = frame.limit(limit + 1).collect()
    if len(rows) > limit:
        raise ValueError('History input exceeds the bounded Delta micro-batch limit')
    return rows


def write_history(clean, path, *, run_id, version, price_bands, dwell_cap_ms, exists, merge):
    from pyspark.sql import Window, functions as F

    entered = perf_counter()
    lookup_started = None
    lookup_finished = None
    advance_finished = None
    spark = clean.sparkSession
    passed = clean.where("judge_result = 'passed' AND session_id IS NOT NULL")
    key = ('replay_run_id', 'session_id')
    states = {}
    static_session_ids = None
    if exists(spark, path):
        affected = passed.select(*key).distinct().alias('incoming')
        lookup_mode = os.getenv('DATA06_DELTA_BROADCAST_SESSION_KEYS', '0')
        if lookup_mode not in ('0', '1'):
            raise ValueError('DATA06_DELTA_BROADCAST_SESSION_KEYS must be 0 or 1')
        if lookup_mode == '1':
            max_keys = int(os.getenv('DATA06_DELTA_BROADCAST_MAX_KEYS', '32000'))
            max_bytes = int(os.getenv('DATA06_DELTA_BROADCAST_MAX_BYTES', '8388608'))
            if max_keys < 1 or max_bytes < 1:
                raise ValueError('Delta broadcast bounds must be positive')
            key_width = F.lit(64)
            for column in key:
                key_width = key_width + F.length(F.encode(F.coalesce(F.col(column), F.lit('')), 'UTF-8'))
            sizes = affected.agg(F.count(F.lit(1)).alias('keys'),
                                 F.coalesce(F.sum(key_width), F.lit(0)).alias('estimated_bytes')).first()
            use_broadcast = sizes['keys'] <= max_keys and sizes['estimated_bytes'] <= max_bytes
            if use_broadcast:
                static_filter = os.getenv('DATA06_DELTA_STATIC_HISTORY_FILTER', '0')
                if static_filter not in ('0', '1'):
                    raise ValueError('DATA06_DELTA_STATIC_HISTORY_FILTER must be 0 or 1')
                if static_filter == '1' and sizes['keys'] <= 8192 and sizes['estimated_bytes'] <= 1048576:
                    static_session_ids = [row.session_id for row in
                                          history_rows(affected.select('session_id').distinct())]
                affected = F.broadcast(affected)
            print('DATA06_GOLD_LOOKUP ' + json.dumps({
                'mode': 'broadcast_keys' if use_broadcast else 'bounded_fallback',
                'keys': sizes['keys'], 'estimated_key_bytes': sizes['estimated_bytes'],
                'static_session_filter': static_session_ids is not None,
                'static_session_ids': len(static_session_ids) if static_session_ids is not None else None,
                'max_keys': max_keys, 'max_estimated_bytes': max_bytes}), flush=True)
        lookup_started = perf_counter()
        newest = Window.partitionBy(*key).orderBy(F.desc('behavior_offset'))
        stored = spark.read.format('delta').load(str(path)).where(F.col('feature_version') == version)
        recent_filter = os.getenv('DATA06_DELTA_RECENT_HISTORY_FILTER', '0')
        if recent_filter not in ('0', '1'):
            raise ValueError('DATA06_DELTA_RECENT_HISTORY_FILTER must be 0 or 1')
        if recent_filter == '1':
            minimum_event_ms = passed.agg(F.min(F.unix_millis('event_time_utc'))).first()[0]
            if minimum_event_ms is not None:
                # The latest predecessor of the same 30-minute session is at
                # least first incoming time minus 30 minutes. No upper bound:
                # a checkpoint retry may encounter a later committed snapshot.
                cutoff_ms = int(minimum_event_ms) - 1_800_000
                stored = stored.where(F.col('event_time_utc') >= F.timestamp_millis(F.lit(cutoff_ms)))
                print('DATA06_GOLD_TIME_PRUNE ' + json.dumps({'cutoff_ms': cutoff_ms}), flush=True)
        if static_session_ids is not None:
            stored = stored.where(F.col('session_id').isin(static_session_ids))
        prior = (stored.alias('stored')
                 .join(affected, F.col('stored.replay_run_id').eqNullSafe(F.col('incoming.replay_run_id'))
                       & (F.col('stored.session_id') == F.col('incoming.session_id')), 'left_semi')
                 .withColumn('_n', F.row_number().over(newest)).where('_n = 1').drop('_n'))
        states = {(row.replay_run_id, row.session_id): row.asDict(recursive=True) for row in history_rows(prior)}
    lookup_finished = perf_counter()
    snapshots = []
    for row in history_rows(passed.orderBy('behavior_partition', 'behavior_offset')):
        event = row.asDict()
        identity = (row.replay_run_id, row.session_id)
        previous = states.get(identity, {})
        if previous:
            if row.behavior_partition != previous['behavior_partition']:
                raise ValueError('The Kafka partition changed within the session')
            if row.behavior_offset <= previous['behavior_offset']:
                continue
        updated = advance(previous, event, version, price_bands, dwell_cap_ms, run_id)
        states[identity] = updated
        snapshots.append(updated)
    advance_finished = perf_counter()
    if snapshots:
        # Spark returns naive timestamps in the UTC worker. Make the write independent of host TZ.
        def utc(value):
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        for state in snapshots:
            for field in ('first_event_time_utc', 'event_time_utc'):
                state[field] = utc(state[field])
            for field in ('recent_products', 'recent_actions'):
                state[field] = [{**item, 'event_time_utc': utc(item['event_time_utc'])} for item in state[field]]
        merge(spark.createDataFrame(snapshots, HISTORY_SCHEMA), path,
              (*key, 'feature_version', 'feature_revision', 'behavior_offset'))

    print('DATA06_GOLD_TIMING ' + json.dumps({'lookup_ms': round((lookup_finished-(lookup_started or entered))*1000, 2), 'advance_ms': round((advance_finished-lookup_finished)*1000, 2), 'merge_ms': round((perf_counter()-advance_finished)*1000, 2), 'total_ms': round((perf_counter()-entered)*1000, 2), 'static_session_filter': static_session_ids is not None, 'output_rows': len(snapshots)}), flush=True)
