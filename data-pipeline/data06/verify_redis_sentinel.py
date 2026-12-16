"""Run against an isolated Sentinel test stack, then stop its initial primary."""

import json
from user_state_storage import load_user_state
import os
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep, time_ns
from types import SimpleNamespace as Row

from redis import ConnectionError, RedisError, TimeoutError, __version__ as redis_py_version

from online_features.daily_interest import publish
from redis_connection import connect_redis
from redis_contract import replace_values, user_key
from redis_sample import compare_sample
from refined import REDIS_APPLY, apply_redis_pipeline, next_user_state


RUN = 'sentinel-test'
DAY = datetime(2019, 11, 2, tzinfo=timezone.utc)
DAILY = 'rec:feat:interest:v1'
INTEREST = 'rec:feat:user:42:interest7d'
CLOCK = f'rec:clock:{RUN}'


def event(offset, kind, product, user=42):
    return Row(origin_partition=0, origin_offset=offset, refined_offset=offset, user_id=user,
               source='replay', source_file='2019-Nov.csv.gz', source_row=offset,
               event_id=f'2019-Nov.csv.gz:{offset}', event_type=kind, product_id=product,
               event_time=f'2019-11-01T23:59:{offset:02d}Z')


def daily_rows():
    last = Row(at=DAY - timedelta(seconds=10), partition=0, offset=1, event_type='view')
    return [Row(user_id=42, items=[Row(product_id=101, parts=[Row(owner='', views=1, carts=0, last=last)])])]


def independently_rebuild(events):
    states = {}
    for row in events:
        key = user_key(RUN, row.user_id)
        states[key] = next_user_state(states.get(key, {}), row)
    return states


def main():
    assert os.getenv('DATA06_REDIS_SENTINEL_MASTER') == RUN
    first = [event(1, 'view', 101), event(2, 'cart', 101), event(3, 'purchase', 101),
             event(4, 'view', 102, 43)]
    extra = event(5, 'view', 103)
    session_key = user_key(RUN, 42)
    with connect_redis(db=0) as sink, connect_redis(db=0) as daily, connect_redis(db=1) as live:
        old_primary = sink.info('server')['run_id']
        assert daily.info('server')['run_id'] == old_primary
        manager = sink.connection_pool.sentinel_manager
        for _ in range(30):
            try:
                quorum = all(node.sentinel_master(RUN)['num-other-sentinels'] == 2
                             for node in manager.sentinels)
                if quorum and sink.info('replication')['connected_slaves'] == 1:
                    break
            except RedisError:
                pass
            sleep(1)
        else:
            raise TimeoutError('Isolated Sentinel quorum or replica did not become ready')
        old_address = manager.discover_master(RUN)
        assert sink.dbsize() == 0
        sink.set('rec:feat:db-probe', 'replay')
        live.set('rec:feat:db-probe', 'live')
        assert live.get('rec:feat:db-probe') == 'live'
        assert sink.get('rec:feat:db-probe') == 'replay'
        apply = sink.register_script(REDIS_APPLY)

        def write(rows):
            return apply_redis_pipeline(sink, apply, RUN, rows, lambda *_: None)

        assert write(first) == (4, 0)
        initial_states = independently_rebuild(first)
        expected = {}
        for key, value in initial_states.items():
            raw = sink.get(key)
            assert load_user_state(raw) == value
            expected[key] = {'type': 'string', 'value': raw}
        daily.hset(CLOCK, 'replay_time_utc', '2019-11-02T00:00:00Z')
        assert publish(daily, daily_rows(), cutoff=DAY, definition_version=1, run_id=RUN)
        for key in (DAILY, CLOCK):
            expected[key] = {'type': 'hash', 'value': daily.hgetall(key)}
        expected[INTEREST] = {'type': 'string', 'value': daily.get(INTEREST)}
        generation = expected[DAILY]['value']['_generation']
        assert json.loads(expected[INTEREST]['value'])['1'][generation][0]['product_id'] == '101'
        # Wait on the same connection as the final test write before cutting the process.
        with daily.pipeline(transaction=False) as pipe:
            _, synced = (pipe.hset(CLOCK, 'replay_time_utc', '2019-11-02T00:00:00Z')
                         .execute_command('WAIT', 1, 9000).execute())
        assert synced >= 1
        assert compare_sample(sink, expected)['match_pct'] == 100
        print('SENTINEL_READY', flush=True)
        started = monotonic()
        while monotonic() - started < 75:
            try:
                new_primary = sink.info('server')['run_id']
                if new_primary != old_primary:
                    break
            except (ConnectionError, TimeoutError):
                pass
            sleep(0.1)
        else:
            raise TimeoutError('Sentinel did not reconnect to a different primary')
        assert daily.info('server')['run_id'] == new_primary
        assert live.info('server')['run_id'] == new_primary
        assert live.get('rec:feat:db-probe') == 'live'
        live.set('rec:feat:after-failover', 'live')
        assert sink.get('rec:feat:after-failover') is None
        assert sink.get('rec:feat:db-probe') == 'replay'
        assert sink.info('replication')['role'] == 'master'
        new_address = manager.discover_master(RUN)
        assert new_address != old_address
        reconnected_at_ms = time_ns() // 1_000_000
        ready_to_reconnect_seconds = round(monotonic() - started, 3)
        promoted = compare_sample(sink, expected)
        assert promoted['match_pct'] == 100
        assert write([extra]) == (1, 0)
        assert write([extra]) == (0, 1)
        recovered = independently_rebuild([*first, extra])
        assert json.loads(sink.get(session_key)) == recovered[session_key]
        daily.hset(CLOCK, 'replay_time_utc', '2019-11-03T00:00:00Z')
        assert publish(daily, daily_rows(), cutoff=DAY + timedelta(days=1), definition_version=1, run_id=RUN)
        assert daily.hget(DAILY, '_as_of').startswith('2019-11-03')
        # Inject one missing key after the real failover. Reuse the Redis replacement
        # step from the Delta recovery job with the independently rebuilt fixture.
        for key in recovered:
            expected[key]['value'] = json.dumps(recovered[key], sort_keys=True)
            assert json.loads(sink.get(key)) == recovered[key]
        for key in (DAILY, CLOCK):
            expected[key]['value'] = daily.hgetall(key)
        expected[INTEREST]['value'] = daily.get(INTEREST)
        replace_values(sink, RUN, recovered)
        sink.delete(session_key)
        missing = compare_sample(sink, expected)
        assert missing['mismatches'] == [{'key': session_key, 'reason': 'missing'}]
        replace_values(sink, RUN, recovered)
        restored = compare_sample(sink, expected)
        assert restored['match_pct'] == 100
        print('SENTINEL_RESULT ' + json.dumps({
            'redis_server_version': sink.info('server')['redis_version'], 'redis_py_version': redis_py_version,
            'sentinels': len(manager.sentinels), 'replicas_before_failure': 1,
            'old_primary': old_address, 'new_primary': new_address,
            'reconnected_at_ms': reconnected_at_ms,
            'ready_to_reconnect_seconds': ready_to_reconnect_seconds,
            'promoted': promoted, 'injected_missing': missing, 'reloaded': restored,
            'online_events_before_failover': len(first), 'online_events_after_failover': 1,
            'duplicate_events_skipped': 1, 'daily_publications': 2,
            'reconnected_without_restarting_clients': True,
            'database_0_1_preserved_after_failover': True,
            'reload_source': 'ordered test events, Redis replacement from recover_redis.py',
        }), flush=True)


if __name__ == '__main__':
    main()
