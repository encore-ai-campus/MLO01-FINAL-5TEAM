"""Async Redis reads shared by recommendation and coupon serving."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json

from redis.exceptions import RedisError
from online_features.interest import split_interest

__all__ = [
    'OnlineFeatureReadError',
    'OnlineFeatureValueError',
    'ACTION_CODES',
    'read_current_session',
    'read_session_features',
    'read_candidate_features',
    'is_action_applied',
    'convert_session_event',
    'parse_session_events',
    'compute_feature_read_at',
    'build_team_prior_interest',
]

ACTION_CODES = {'view': 0, 'cart': 1, 'purchase': 2}


class OnlineFeatureReadError(RuntimeError):
    """The store could not return a readable response."""


class OnlineFeatureValueError(ValueError):
    """The stored session event list or feature payload failed validation."""


@dataclass(frozen=True)
class _FallbackPriorSessionItem:
    views: int
    carted: bool
    last_at: int


@dataclass(frozen=True)
class _FallbackTeamPriorInterest:
    event_id: str
    user_id: str | None
    session_id: str
    as_of: int
    items: dict


def _prior_interest_types():
    try:
        from ml.rec_model.candidates.team_prior_interest import PriorSessionItem, TeamPriorInterest
        return PriorSessionItem, TeamPriorInterest
    except ImportError:
        return _FallbackPriorSessionItem, _FallbackTeamPriorInterest


def _time(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    else:
        raise OnlineFeatureValueError('Expected an ISO-8601 timestamp')
    if parsed.tzinfo is None:
        raise OnlineFeatureValueError('Expected a timestamp with a timezone')
    return parsed.astimezone(timezone.utc)


def _utc_seconds(value):
    return int(_time(value).timestamp())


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


def convert_session_event(raw_item, order):
    """Convert one Redis session event entry into model-ready fields (UTC seconds)."""
    if isinstance(raw_item, (bytes, bytearray)):
        raw_item = raw_item.decode('utf-8')
    if isinstance(raw_item, str):
        try:
            raw_item = json.loads(raw_item)
        except ValueError as exc:
            raise OnlineFeatureValueError('Invalid JSON in session events') from exc
    if not isinstance(raw_item, dict):
        raise OnlineFeatureValueError('Session event entry must be an object')

    event_id = raw_item.get('event_id')
    if not isinstance(event_id, str) or not event_id:
        raise OnlineFeatureValueError('Session event missing event_id')

    event_type = raw_item.get('event_type')
    if event_type not in ACTION_CODES:
        raise OnlineFeatureValueError(f'Unsupported session event_type: {event_type}')

    raw_product = raw_item.get('product_id')
    if type(raw_product) is bool or not isinstance(raw_product, (int, str)):
        raise OnlineFeatureValueError('Invalid session event product_id')
    if isinstance(raw_product, str):
        if not raw_product.isascii() or not raw_product.isdecimal():
            raise OnlineFeatureValueError('Invalid session event product_id')
        product_id = int(raw_product)
    else:
        product_id = raw_product
    if product_id < 1 or product_id >= 2**63:
        raise OnlineFeatureValueError('Session event product_id out of range')

    raw_time = raw_item.get('occurred_at') or raw_item.get('event_time')
    try:
        dt = _time(raw_time)
    except ValueError as exc:
        raise OnlineFeatureValueError('Invalid session event timestamp') from exc
    ts = int(dt.timestamp())

    raw_seq = raw_item.get('event_seq', raw_item.get('sequence', order))
    if type(raw_seq) is not int or raw_seq < 0:
        raise OnlineFeatureValueError('Invalid session event sequence')

    source = raw_item.get('source')
    if source is not None and (not isinstance(source, str) or not source):
        raise OnlineFeatureValueError('Invalid session event source')

    user_id = raw_item.get('user_id')
    if user_id is not None and not isinstance(user_id, str):
        raise OnlineFeatureValueError('Invalid session event user_id')
    if user_id == '':
        user_id = None

    return {
        'event_id': event_id,
        'product_id': product_id,
        'action': ACTION_CODES[event_type],
        'event_type': event_type,
        'ts': ts,
        'event_time': _stamp(dt),
        'order': order,
        'user_id': user_id,
        'session_id': raw_item.get('session_id') or raw_item.get('session_start_event_id'),
        'session_start_event_id': raw_item.get('session_start_event_id') or raw_item.get('session_id'),
        'raw_session_id': raw_item.get('raw_session_id'),
        'source': source or 'web',
        'event_seq': raw_seq,
    }


def parse_session_events(raw_items):
    """Parse an ordered Redis list of session events and reject duplicates or time reversals."""
    if not raw_items:
        return []
    events = []
    seen_ids = set()
    prev_ts = None
    for order, raw in enumerate(raw_items):
        event = convert_session_event(raw, order)
        if event['event_id'] in seen_ids:
            raise OnlineFeatureValueError('Duplicate event_id in session events')
        if prev_ts is not None and event['ts'] < prev_ts:
            raise OnlineFeatureValueError('Timestamp reversal in session events')
        seen_ids.add(event['event_id'])
        prev_ts = event['ts']
        events.append(event)
    return events


def compute_feature_read_at(replay_time, anchor_event, prior_interest_items):
    """Start at replay_time and lift to max(replay_time, anchor ts, prior interest last item ts)."""
    read_ts = _utc_seconds(replay_time)
    if anchor_event is not None:
        anchor_ts = anchor_event['ts'] if 'ts' in anchor_event else _utc_seconds(anchor_event['event_time'])
        if anchor_ts > read_ts:
            read_ts = anchor_ts
    for item in prior_interest_items or ():
        prev = item.get('previous_sessions') if isinstance(item, dict) and 'previous_sessions' in item else item
        if not prev:
            continue
        raw_item_time = prev.get('event_time_utc')
        if raw_item_time is not None:
            item_ts = _utc_seconds(raw_item_time)
            if item_ts > read_ts:
                read_ts = item_ts
    return datetime.fromtimestamp(read_ts, tz=timezone.utc)


def build_team_prior_interest(anchor_event, prior_interest_items, feature_read_at):
    """Build TeamPriorInterest anchored to feature_read_at, empty when anchor has no user."""
    PriorSessionItem, TeamPriorInterest = _prior_interest_types()
    as_of = _utc_seconds(feature_read_at)
    if anchor_event is None:
        return TeamPriorInterest('', None, '', as_of, {})
    anchor_user = anchor_event.get('user_id') or None
    anchor_session = anchor_event.get('session_id') or anchor_event.get('session_start_event_id') or ''
    if anchor_user is None:
        return TeamPriorInterest(anchor_event['event_id'], None, anchor_session, as_of, {})
    prior = {}
    for row in prior_interest_items or ():
        prev = row.get('previous_sessions') if isinstance(row, dict) and 'previous_sessions' in row else row
        if not prev:
            continue
        pid = int(row['product_id'])
        prior[pid] = PriorSessionItem(prev['views'], prev['carted'], _utc_seconds(prev['event_time_utc']))
    return TeamPriorInterest(anchor_event['event_id'], anchor_user, anchor_session, as_of, prior)


# Redis read contract: data06 ad0e6962 (the model conversion helpers above are serving-local).
def feature_database(replay_run_id):
    if replay_run_id is not None and (not isinstance(replay_run_id, str) or not replay_run_id.strip()):
        raise ValueError('Use a nonempty replay run ID, or None for live traffic')
    return 0 if replay_run_id is not None else 1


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
                interest = (json.dumps(slots[interest[3]]), *interest[1:])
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
