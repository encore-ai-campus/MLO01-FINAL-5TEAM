"""Shared schema-2 replay fixtures for data07/data08 recovery verification."""
from datetime import datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5

BASE = datetime(2019, 11, 17, tzinfo=timezone.utc)
PRODUCED = '2026-12-03T00:00:00Z'


def replay_event(run, seq, user, seconds, product=51, kind='view'):
    at = (BASE + timedelta(seconds=seconds)).isoformat()
    return dict(schema_version='2', source='replay', replay_run_id=run,
        event_id=f'{run}.csv.gz:{seq}', source_file=f'{run}.csv.gz', source_row=seq,
        sequence=seq, raw_session_id=f'replay-{user}', user_id=str(user), product_id=str(product),
        event_type=kind, occurred_at=at, replay_clock_at=at, produced_at=PRODUCED,
        category_id='9', category_code='fixture', brand='fixture', price=10.0)


def replay_prefix(run):
    # Exactly the data07 partial-publication fixture, now using the schema-2 contract.
    return [(0, replay_event(run, 0, 71, 0)), (0, replay_event(run, 1, 71, 1, 52)),
            (1, replay_event(run, 2, 72, 0)), (1, replay_event(run, 3, 72, 1, 53))]


def web_event(run, seq, seconds, kind='view'):
    at = (BASE + timedelta(seconds=seconds)).isoformat()
    return dict(schema_version='2', source='web', replay_run_id=run,
        raw_session_id='web-' + str(uuid5(NAMESPACE_URL, run + '-browser')),
        event_id='web:' + str(uuid5(NAMESPACE_URL, run + '-event-' + str(seq))),
        source_file=None, source_row=None, sequence=seq, user_id='web-17',
        product_id=str(200 + seq), event_type=kind, occurred_at=at, replay_clock_at=at,
        produced_at=PRODUCED, category_id='9', category_code='fixture', brand='fixture', price=10.0)
