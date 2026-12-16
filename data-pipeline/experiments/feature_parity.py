"""Compare ordered serving replay with the actual offline training replay."""
import argparse
import json
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data06.user_state_storage import load_user_state
from reco.core import DAY, FEATURES, Event, State, generate, iso, timestamp
from reco.evaluate_cumulative import read_month, replay_month
from reco.team_replay import FixedRelations, load_policy


def session_snapshot(state, event):
    _, events, _ = state.context(event)
    return {
        'id': event.session,
        'start_event_id': events[0].event_id,
        'start_time': events[0].ts,
        'last_event_id': events[-1].event_id,
        'last_time': events[-1].ts,
        'elapsed_seconds': event.ts - events[0].ts,
        'action_count': len(events),
        'views': dict(Counter(row.item for row in events if row.action == 0)),
        'carts': dict(Counter(row.item for row in events if row.action == 1)),
        'purchased_items_30d': sorted({item for _, item in state.purchases[event.user]}),
    }


def compare(events, query_ids, relations, config, database):
    order_key = lambda event: (event.ts, event.source, event.row_no)
    events = sorted(events, key=order_key)
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute('CREATE TABLE events(event_id TEXT PRIMARY KEY, ts INTEGER, row_no INTEGER, source TEXT, '
                     'user_id INTEGER, item_id INTEGER, action INTEGER, category TEXT, brand TEXT, '
                     'price REAL, raw_session TEXT)')
        conn.executemany('INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', [
            (e.event_id, e.ts, e.row_no, e.source, e.user, e.item, e.action,
             e.category, e.brand, e.price, e.raw_session) for e in reversed(events)
        ])
    live = State(config)
    live_requests = {}
    for event in events:
        event = replace(event)
        live.observe_live(event)
        if event.event_id in query_ids:
            query = generate(live, event, relations, config['request_weights'])
            live_requests[event.event_id] = (session_snapshot(live, event), query)
    offline, sessions = read_month(database, events[0].ts, events[-1].ts + 1,
                                   config['session_gap_seconds'], config['session_gap_boundary'])
    request_ids = [e.event_id for e in offline if e.event_id in query_ids]
    assert set(request_ids) == set(live_requests) == query_ids
    plan = {e.order: 'test' for e in offline if e.event_id in query_ids}
    batch_sessions = {}

    def measure(state, event, query):
        batch_sessions[event.event_id] = session_snapshot(state, event)

    batch_queries = replay_month(database, offline, sessions, plan, FixedRelations(relations, events[0].ts),
                                 config, query_features=measure)
    candidate_rows = 0
    feature_values = {name: set() for name in FEATURES}
    for event_id, batch in zip(request_ids, batch_queries, strict=True):
        live_session, online = live_requests[event_id]
        assert batch_sessions[event_id] == live_session, event_id
        for key in ('items', 'sources', 'excluded'):
            assert batch[key] == online[key], (event_id, key)
        assert batch['features'].dtype == online['features'].dtype == np.float32
        assert batch['features'].shape == online['features'].shape == (len(batch['items']), len(FEATURES))
        np.testing.assert_array_equal(batch['features'], online['features'], err_msg=event_id)
        candidate_rows += len(batch['items'])
        for name, column in zip(FEATURES, online['features'].T, strict=True):
            feature_values[name].update(column)
    counts = {'event_count': len(events), 'request_count': len(query_ids), 'candidate_rows': candidate_rows,
              'feature_cells_compared': candidate_rows * len(FEATURES), 'session_mismatches': 0,
              'feature_mismatches': 0,
              'features_with_more_than_one_value': [name for name, values in feature_values.items() if len(values) > 1]}
    return counts, live_requests


def fixture():
    t = timestamp('2019-11-01T00:00:00Z')
    rows = [
        ('expired_purchase', t - 30 * DAY, 1, 50, 2, 10),
        ('recent_purchase', t - 30 * DAY + 1, 1, 51, 2, 10),
        ('history_out', t - 7 * DAY - 1, 1, 61, 0, 15),
        ('history_in', t - 7 * DAY, 1, 62, 0, 15),
        ('known', t - 3600, 3, 21, 0, 30),
        ('cart', t - 1800, 1, 20, 1, 30),
        ('repeat_view', t - 1800, 1, 20, 0, 30),
        ('buy_candidate', t - 120, 3, 60, 2, 25),
        ('metadata_null', t, 3, 20, 0, None),
        ('boundary', t, 1, 10, 0, 25),
        ('same_second_future', t, 1, 21, 1, 30),
        ('new_visit', t + 1801, 1, 22, 0, 0),
        ('cold', t + 1801, 4, 10, 0, 25),
    ]
    # Keep the fixed request exactly 30 minutes after that user's preceding event.
    events = [Event(event_id, ts, order, 'fixture', user, item, action,
                    'unknown' if price is None else 'shoes', 'unknown' if price is None else 'brand',
                    price, 'raw-id-changes' if event_id == 'boundary' else '')
              for order, (event_id, ts, user, item, action, price) in enumerate(rows)]
    return events, {'boundary', 'same_second_future', 'new_visit', 'cold'}, {
        10: [(20, .9), (21, .8), (50, .7), (51, .6), (60, .5)], 20: [(10, .8)]
    }


def assert_fixture(requests):
    positions = {name: i for i, name in enumerate(FEATURES)}
    session, boundary = requests['boundary']
    candidate = dict(zip(boundary['items'], boundary['features'], strict=True))
    assert session['start_event_id'] == 'cart' and session['elapsed_seconds'] == 1800
    assert session['action_count'] == 3 and session['views'] == {20: 1, 10: 1} and session['carts'] == {20: 1}
    assert session['purchased_items_30d'] == [51] and boundary['excluded'] == {10, 51}
    assert 62 in candidate and 61 in candidate
    assert candidate[62][positions['last_item_gap_log']] > 0 and candidate[61][positions['last_item_gap_log']] == -1
    assert candidate[20][positions['price_missing']] == 1 and candidate[20][positions['price_distance']] == 0
    assert candidate[20][positions['session_carted']] == 1 and candidate[20][positions['session_views']] > 0
    assert candidate[21][positions['session_carted']] == 0 and candidate[21][positions['last_item_gap_log']] == -1
    assert candidate[60][positions['purchase_popularity_log']] > 0
    assert requests['same_second_future'][0]['carts'][21] == 1
    assert requests['new_visit'][0]['action_count'] == 1 and requests['new_visit'][0]['start_event_id'] == 'new_visit'
    assert requests['cold'][0]['action_count'] == 1


def load_events(database, query, values):
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        return [Event(*row) for row in conn.execute(
            f'SELECT * FROM events WHERE {query} ORDER BY ts,source,row_no', values)]


def verify_redis(database, run_id, config):
    from redis import Redis

    earliest = timestamp('2019-11-01T00:00:00Z')
    rows = load_events(database, 'ts >= ? AND ts < ?', (earliest, earliest + DAY))[:180]
    assert len(rows) == 180
    state = State(config)
    totals = Counter()
    latest = {}
    for event in rows:
        state.observe_live(event)
        totals[event.user] += 1
        latest[event.user] = event
    with Redis.from_url('redis://127.0.0.1:36479/0', decode_responses=True, socket_timeout=5) as client:
        key_prefix = f'data06:{run_id}:user:'
        assert {int(key.removeprefix(key_prefix)) for key in client.scan_iter(match=key_prefix + '*')} == set(latest)
        for user_id, last in latest.items():
            session = session_snapshot(state, last)
            actual = load_user_state(client.get(f'{key_prefix}{user_id}'))['features']
            assert actual == {'event_count': totals[user_id], 'last_event_id': session['last_event_id'],
                              'last_event_time': iso(session['last_time']).replace('+00:00', 'Z'),
                              'session_start_event_id': session['start_event_id'],
                              'viewed_product_ids': sorted(session['views']), 'carted_product_ids': sorted(session['carts']),
                              'purchased_product_ids_30d': session['purchased_items_30d']}, user_id
    return {'run_id': run_id, 'accepted_events': len(rows), 'users': len(latest), 'session_state_mismatches': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=Path, default=ROOT / 'data/events-through-dec-2pct.sqlite')
    parser.add_argument('--cf-bundle', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--redis-run')
    options = parser.parse_args()
    config = load_policy()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        sample, queries, relations = fixture()
        boundary, results = compare(sample, queries, relations, config, path / 'fixture.sqlite')
        assert_fixture(results)
        start = timestamp('2019-11-17T12:37:00Z')
        rows = load_events(options.events, 'ts >= ? AND ts < ?', (start, start + 180))
        assert len(rows) == 556
        relations = {int(item): neighbors for item, neighbors in json.loads(
            (options.cf_bundle / 'neighbors.json').read_text(encoding='utf-8')).items()}
        real, _ = compare(rows, {row.event_id for row in rows if row.action != 2},
                          relations, config, path / 'november.sqlite')
    report = {'feature_order': FEATURES, 'feature_dtype': 'float32', 'fixture': boundary, 'november_sample': real,
              'november_window_utc': [iso(start), iso(start + 180)],
              'scope': 'Local ordered serving replay vs batch training replay using the base candidate policy.'}
    if options.redis_run:
        report['spark_redis_session_snapshot'] = verify_redis(options.events, options.redis_run, config)
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
