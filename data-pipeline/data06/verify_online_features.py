"""Exercise the daily Spark aggregation and async contract against a local Redis."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import redis
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from online_features import (OnlineFeatureReadError, is_action_applied, read_candidate_features,
                             read_current_session, read_session_features)
from online_features.daily_interest import daily_interest, publish, read_events
from refined import REDIS_APPLY, apply_recent_actions, record_filtered_positions
from stream import spark_session


async def verify(url, definition, run, at):
    async with Redis.from_url(url, decode_responses=True, socket_timeout=3) as client:
        at_publication = await read_session_features(client, 'missing', '1001', definition, at, replay_run_id=run)
        assert at_publication['recent_interest'] is None
        after = '2019-11-18T00:06:00Z'
        result = await read_session_features(client, 'missing', '1001', definition, after, replay_run_id=run)
        interest = result['recent_interest']
        assert interest['as_of'] == '2019-11-18T00:00:00Z' and interest['available_at'] == at
        products = interest['features']
        assert len(products) == 30 and len({row['product_id'] for row in products}) == 30
        assert products[20]['product_id'] == '3' and products[20]['carted']
        assert [row['product_id'] for row in products[:3]] == ['2', '25', '24']
        assert products[0]['event_type'] == 'cart'
        assert not {'98', '99'} & {row['product_id'] for row in products}
        assert result['purchase_history']['items'] == {'2': '2019-10-19T00:06:01Z'}
        assert result['user_batch']['features'] == {'views_30d': 4}
        assert (await read_session_features(client, 'missing', None, definition, after, replay_run_id=run))['recent_interest'] is None
        assert (await read_candidate_features(client, ['1', '2', '1'], definition, replay_run_id=run)) == {
            '1': {'features': {'popularity': 5}, 'definition_version': definition,
                  'as_of': '2019-11-18T00:00:00Z', 'available_at': at},
            '2': None,
        }
        current = await read_current_session(client, f'web-{run}', replay_run_id=run)
        assert current['session_id'] is None
        assert is_action_applied(current['processed_position'], dict(run_id=run, partition=1, offset=13))
        assert not is_action_applied(current['processed_position'], dict(run_id=run, partition=0, offset=13))
        assert (await read_current_session(client, f'never-{run}', replay_run_id=run)) is None
        a = await read_session_features(client, f'{run}-a', '1001', definition, after, replay_run_id=run)
        by_product = {row['product_id']: row for row in a['interest_products']}
        assert by_product['25']['current_session']['views'] == 1
        assert by_product['25']['previous_sessions'] is None
        assert by_product['2']['previous_sessions']['carted']
        assert by_product['99']['current_session']['views'] == 1
        assert by_product['99']['previous_sessions'] is None
        assert a['today_interest']['revisions']['2019-11-18']['revision'] == 2
        assert len(a['interest_products']) == 32
    async with Redis(host='127.0.0.1', port=1, socket_timeout=.2) as unavailable:
        try:
            await read_current_session(unavailable, 'missing', replay_run_id=run)
        except OnlineFeatureReadError:
            pass
        else:
            raise AssertionError('A connection failure must not be returned as missing data')


def main():
    spark = spark_session('verify-online-features')
    run = uuid4().hex[:10]
    definition = f'fixture-{run}'
    url = 'redis://redis:6379/0'
    clock = f'rec:clock:{run}'
    active = f'rec:feat:interest:v{definition}'
    user = f'rec:feat:user:v{definition}:1001'
    item = f'rec:feat:item:v{definition}:1'
    purchased = 'rec:feat:user:1001:purchased'
    current = f'rec:feat:current_session:web-{run}'
    cutoff = datetime(2019, 11, 18, tzinfo=timezone.utc)
    published_at = '2019-11-18T00:05:00Z'
    rows = [(1001, i, 'view', cutoff - timedelta(minutes=27 - i), 0, i) for i in range(1, 26)]
    rows += [(1001, 1, 'purchase', cutoff - timedelta(seconds=1), 0, 26),
             (1001, 2, 'cart', cutoff - timedelta(seconds=1), 1, 1),
             (1001, 3, 'cart', cutoff - timedelta(hours=1), 0, 34),
             (1001, 99, 'view', cutoff, 0, 27),
             (1001, 98, 'view', cutoff - timedelta(days=7, seconds=1), 0, 28),
             (1002, 77, 'view', cutoff - timedelta(days=7), 0, 29)]
    rows += [(1001, i, 'cart', cutoff - timedelta(hours=2, seconds=i), 0, i + 100) for i in range(31, 43)]
    try:
        schema = ('user_id long, product_id long, event_type string, event_time timestamp, '
                  'origin_partition int, origin_offset long, source string, run_id string, status string, session_id string')
        before_cutoff = cutoff - timedelta(milliseconds=1)
        probes = [(1001, 101, 'view', before_cutoff, 0, 30, 'loadtest', run, 'accepted', 'test'),
                  (1001, 102, 'view', before_cutoff, 0, 31, 'replay', run, 'duplicate', 'test'),
                  (1001, 103, 'view', before_cutoff, 0, 32, 'replay', 'another-run', 'accepted', 'test')]
        with TemporaryDirectory() as folder:
            path = folder + '/refined'
            spark.createDataFrame([(*row, 'replay', run, 'accepted', f'{run}-a' if row[1] == 25 else 'batch')
                                   for row in rows] + probes, schema
                                  ).write.format('delta').save(path)
            later = [(1001, 104, 'view', before_cutoff, 0, 33, 'replay', run, 'accepted', 'test')]
            spark.createDataFrame(later, schema).write.format('delta').mode('append').save(path)
            snapshot = daily_interest(read_events(spark, path, 0, run), cutoff).collect()
        assert not {'101', '102', '103', '104'} & {
            str(item.product_id) for row in snapshot for item in row.items}
        assert len(snapshot) == 2 and next(row for row in snapshot if row.user_id == 1002).items[0].product_id == 77
        with redis.Redis.from_url(url, decode_responses=True, socket_timeout=3) as client:
            try:
                client.hset(clock, 'replay_time_utc', published_at)
                assert publish(client, snapshot, cutoff=cutoff, definition_version=definition, run_id=run)
                assert not publish(client, snapshot, cutoff=cutoff, definition_version=definition, run_id=run)
                try:
                    publish(client, [], cutoff=cutoff + timedelta(days=1), definition_version=definition,
                            run_id=f'missing-{run}')
                except ResponseError:
                    assert client.exists('rec:feat:user:1001:interest7d')
                else:
                    raise AssertionError('The previous list must survive an interrupted publication')
                meta = dict(as_of='2019-11-18T00:00:00Z', available_at=published_at)
                client.hset(user, mapping=dict(**meta, features='{"views_30d": 4}'))
                client.hset(item, mapping=dict(**meta, features='{"popularity": 5}'))
                client.hset(purchased, mapping={'items': json.dumps({
                    '1': '2019-10-19T00:06:00Z', '2': '2019-10-19T00:06:01Z'}),
                    'last_positions': json.dumps({'1': f'{run}:1:12'})})
                filtered = [SimpleNamespace(source='web', raw_session_id=f'web-{run}',
                                            origin_partition=1, origin_offset=offset) for offset in (13, 12)]
                record_filtered_positions(client, run, filtered, 60)
                day = 'rec:feat:user:1001:interest_day:2019-11-18'
                client.delete(day)
                def action(browser, item_id, partition, minute):
                    return SimpleNamespace(source='web', raw_session_id=f'web-{run}-{browser}', user_id=1001,
                                           product_id=item_id, event_type='view', event_seq=None, sequence=1,
                                           event_id=f'{run}-event-{browser}', session_id=f'{run}-{browser}',
                                           event_time=f'2019-11-18T00:0{minute}:00Z', origin_partition=partition,
                                           origin_offset=0, refined_offset=0)

                actions = [action('a', 99, 0, 1), action('b', 100, 1, 2)]
                requests = SimpleNamespace(ttl=60, publish=lambda *_: None)
                write = client.register_script(REDIS_APPLY)
                assert apply_recent_actions(client, write, run, actions, lambda *_: None, requests) == (2, 0)
                assert apply_recent_actions(client, write, run, actions, lambda *_: None, requests) == (0, 2)
                asyncio.run(verify(url, definition, run, published_at))
                next_time = '2019-11-19T00:05:00Z'
                client.hset(clock, 'replay_time_utc', next_time)
                assert publish(client, [], cutoff=cutoff + timedelta(days=1), definition_version=definition, run_id=run)

                async def verify_rollover():
                    async with Redis.from_url(url, decode_responses=True, socket_timeout=3) as online:
                        prior = await read_session_features(online, 'missing', '1001', definition, next_time, replay_run_id=run)
                        assert prior['recent_interest']['as_of'] == '2019-11-18T00:00:00Z'
                        after = await read_session_features(online, 'missing', '1001', definition, '2019-11-19T00:06:00Z', replay_run_id=run)
                        assert after['recent_interest'] is None

                asyncio.run(verify_rollover())
            finally:
                client.delete(clock, active, active + ':previous', user, item, purchased, current,
                              'rec:feat:user:1001:interest_day:2019-11-18')
        print('ONLINE_FEATURES_VERIFIED ' + json.dumps({
            'interest_max': 30, 'combined_products': 32, 'interest_users': len(snapshot), 'no_same_day_actions': True,
            'pinned_delta_version': 0, 'other_source_run_and_duplicate_excluded': True,
            'same_publication_time_hidden': True, 'previous_snapshot_retained_after_failure': True,
            'previous_snapshot_used_at_rollover': True,
            'purchase_boundary_days': 30, 'filtered_only_position': True,
            'async_missing_and_connection_error_distinguished': True,
            'alternating_browsers_and_midnight_session_excluded_from_previous': True,
            'same_day_duplicate_did_not_increment_revision_or_views': True,
        }), flush=True)
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
