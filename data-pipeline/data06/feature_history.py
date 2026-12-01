"""Deterministic, incremental session snapshots for passed action events."""
from bisect import bisect_left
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


def write_history(clean, path, *, run_id, version, price_bands, dwell_cap_ms, exists, merge):
    from pyspark.sql import Window, functions as F

    spark = clean.sparkSession
    passed = clean.where("judge_result = 'passed' AND session_id IS NOT NULL")
    key = ('replay_run_id', 'session_id')
    states = {}
    if exists(spark, path):
        affected = passed.select(*key).distinct().alias('incoming')
        newest = Window.partitionBy(*key).orderBy(F.desc('behavior_offset'))
        prior = (spark.read.format('delta').load(str(path)).where(F.col('feature_version') == version).alias('stored')
                 .join(affected, F.col('stored.replay_run_id').eqNullSafe(F.col('incoming.replay_run_id'))
                       & (F.col('stored.session_id') == F.col('incoming.session_id')), 'left_semi')
                 .withColumn('_n', F.row_number().over(newest)).where('_n = 1').drop('_n'))
        states = {(row.replay_run_id, row.session_id): row.asDict(recursive=True) for row in prior.toLocalIterator()}
    snapshots = []
    for row in passed.orderBy('behavior_partition', 'behavior_offset').toLocalIterator():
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
