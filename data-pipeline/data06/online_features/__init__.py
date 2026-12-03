"""Async Redis reads shared by recommendation and coupon serving."""
import json
from datetime import datetime, timedelta, timezone

from redis.exceptions import RedisError
from online_features.interest import split_interest
from online_features.interest_storage import decode_items
from redis_connection import feature_database

__all__ = ['OnlineFeatureReadError', 'read_current_session', 'read_session_features',
           'read_candidate_features', 'is_action_applied']


class OnlineFeatureReadError(RuntimeError):
    """The store could not return a readable response."""


def _time(value):
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Expected a timestamp with a timezone')
    return parsed.astimezone(timezone.utc)


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def _position(value):
    if not value:
        return None
    run_id, partition, offset = value.rsplit(':', 2)
    return {'run_id': run_id, 'partition': int(partition), 'offset': int(offset)}


def is_action_applied(processed_position, last_action_position, *, pending=False):
    if pending or processed_position is None or last_action_position is None:
        return False
    return (processed_position['run_id'] == last_action_position['run_id']
            and processed_position['partition'] == last_action_position['partition']
            and processed_position['offset'] >= last_action_position['offset'])


async def _execute(pipeline):
    try:
        return await pipeline.execute()
    except RedisError as exc:
        raise OnlineFeatureReadError('Online feature lookup failed') from exc


def _client(redis, replay_run_id):
    db = feature_database(replay_run_id)
    client = redis[db] if isinstance(redis, dict) else redis
    if int(client.connection_pool.connection_kwargs.get('db', 0)) != db:
        raise ValueError(f'Use a dedicated Redis connection fixed to database {db}')
    return client


async def read_current_session(redis, message_key, *, replay_run_id):
    """Read with a redis.asyncio client configured with decode_responses=True."""
    redis = _client(redis, replay_run_id)
    try:
        row = await redis.hgetall(f'rec:feat:current_session:{message_key}')
    except RedisError as exc:
        raise OnlineFeatureReadError('Current session lookup failed') from exc
    if not row:
        return None
    return {'session_id': row.get('session_id') or None,
            'processed_position': _position(row.get('processed_position')),
            'last_accepted_at': row.get('last_accepted_at') or None,
            'purchased': row.get('purchased') == '1' if row.get('session_id') else None}


def _batch(row, definition_version, replay_time=None):
    if not row:
        return None
    available_at = row['available_at']
    if replay_time is not None and _time(available_at) >= replay_time:
        return None
    return {'features': json.loads(row['features']), 'definition_version': str(definition_version),
            'as_of': row['as_of'], 'available_at': available_at}


def _purchase_history(row, replay_time):
    if not row:
        return None
    cutoff = replay_time - timedelta(days=30)
    return {'items': {item: at for item, at in json.loads(row['items']).items()
                      if cutoff < _time(at) <= replay_time},
            'last_positions': {int(partition): _position(position)
                               for partition, position in json.loads(row['last_positions']).items()}}


def _interest(values, definition_version, replay_time):
    features, as_of, available_at, _ = values
    row = {'features': features, 'as_of': as_of, 'available_at': available_at} if features else None
    return _batch(row, definition_version, replay_time)


async def read_session_features(redis, session_id, user_id, definition_version, replay_time, *,
                                replay_run_id, raw_session_id=None):
    redis = _client(redis, replay_run_id)
    at = _time(replay_time)
    session = f'rec:feat:session:{session_id}'
    days = [(at.date() - timedelta(days=1)).isoformat(), at.date().isoformat()]
    async with redis.pipeline(transaction=True) as pipe:
        pipe.hgetall(session).lrange(session + ':recent', 0, 19)
        pipe.lrange(session + ':events', 0, -1)
        if raw_session_id is not None:
            pipe.hgetall(f'rec:feat:browser:{raw_session_id}:purchased')
        if user_id is not None:
            interest_key = f'rec:feat:interest:v{definition_version}'
            pipe.hgetall(f'rec:feat:user:{user_id}:purchased')
            pipe.hmget(interest_key, str(user_id), '_as_of', '_available_at', '_generation')
            pipe.hmget(interest_key + ':previous', str(user_id), '_as_of', '_available_at', '_generation')
            pipe.get(f'rec:feat:user:{user_id}:interest7d')
            pipe.hgetall(f'rec:feat:user:v{definition_version}:{user_id}')
            for day in days:
                pipe.hmget(f'rec:feat:user:{user_id}:interest_day:{day}', 'state', 'revision', 'run_id')
        row, recent, current_events, *user_rows = await _execute(pipe)
    browser = user_rows.pop(0) if raw_session_id is not None else None
    snapshot = None if not row else {
        'features': json.loads(row['features']), 'recent_viewed_products': recent,
        'as_of': row.get('as_of'), 'available_at': row.get('available_at'),
        'feature_revision': row.get('feature_revision'),
    }
    result = {'session': snapshot, 'purchase_history': None, 'recent_interest': None, 'user_batch': None,
              'today_interest': None, 'interest_products': [],
              'current_events': [json.loads(event) for event in current_events],
              'browser_purchase_history': _purchase_history(browser, at),
              'browser_purchases': list((_purchase_history(browser, at) or {}).get('items', {}))}
    if user_id is not None:
        bought, interest, previous_interest, user_interest, batch, *day_rows = user_rows
        # A user absent from an already visible snapshot has dropped out of the window.
        # Only an unpublished snapshot may fall back to the previous one.
        if interest[2] and _time(interest[2]) >= at:
            interest = previous_interest
        if user_interest and interest[3]:
            slots = json.loads(user_interest).get(str(definition_version), {})
            if interest[3] in slots:
                interest = (json.dumps(decode_items(slots[interest[3]])), *interest[1:])
        recent_interest = _interest(interest, definition_version, at)
        cutoff_day = _time(interest[1]).date().isoformat() if interest[1] else days[0]
        contributions, revisions = [], {}
        for day, (state, revision, run_id) in zip(days, day_rows, strict=True):
            if state and day >= cutoff_day and (not row or row.get('run_id') in (None, run_id)):
                contributions.append(json.loads(state)['products'])
                revisions[day] = {'run_id': run_id, 'revision': int(revision)}
        batch_parts = {}
        if recent_interest:
            for item in recent_interest['features']:
                portions = item.get('portions')
                if portions is None:
                    timestamp = _time(item['event_time_utc']).isoformat(timespec='microseconds')
                    portions = {'': {**{k: v for k, v in item.items() if k != 'product_id'},
                                     'views': item.get('views', 0), 'carted': item.get('carted', False),
                                     'order': [timestamp, 0, '0']}}
                batch_parts[item['product_id']] = portions
        result.update(purchase_history=_purchase_history(bought, at), recent_interest=recent_interest,
                      user_batch=_batch(batch, definition_version, at),
                      today_interest={'products': split_interest(contributions, session_id),
                                      'revisions': revisions} if revisions else None,
                      interest_products=split_interest([batch_parts, *contributions], session_id))
    return result


async def read_candidate_features(redis, product_ids, definition_version, *, replay_run_id):
    redis = _client(redis, replay_run_id)
    product_ids = list(dict.fromkeys(map(str, product_ids)))
    if not product_ids:
        return {}
    async with redis.pipeline(transaction=True) as pipe:
        for product_id in product_ids:
            pipe.hgetall(f'rec:feat:item:v{definition_version}:{product_id}')
        rows = await _execute(pipe)
    return {product_id: _batch(row, definition_version) for product_id, row in zip(product_ids, rows, strict=True)}
