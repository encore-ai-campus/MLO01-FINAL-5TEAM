"""Serving adapters and recovery gate around the shared data06 Redis reader."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json

from redis.exceptions import RedisError, ResponseError, TimeoutError as RedisTimeoutError
from data06.online_features import (
    OnlineFeatureReadError,
    is_action_applied,
    read_candidate_features,
    read_current_session,
    read_session_features,
)
from data06.redis_connection import feature_database

__all__ = [
    'OnlineFeatureReadError',
    'OnlineFeatureValueError',
    'RedisNotReadyError',
    'check_redis_recovery_ready',
    'read_verified_hashes',
    'is_redis_timeout',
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


class OnlineFeatureValueError(ValueError):
    """The stored session event list or feature payload failed validation."""


class RedisNotReadyError(OnlineFeatureReadError):
    """The current Redis process has not passed recovery verification."""


def is_redis_timeout(error):
    """Preserve socket timeout classification through the public reader's wrapper."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, RedisTimeoutError):
            return True
        error = error.__cause__
    return False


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
    """Keep clock precision; model adapters separately convert their inputs to seconds."""
    read_at = _time(replay_time)
    if anchor_event is not None:
        if anchor_event.get('event_time') is not None:
            anchor_at = _time(anchor_event['event_time'])
        else:
            anchor_at = datetime.fromtimestamp(anchor_event['ts'], tz=timezone.utc)
        read_at = max(read_at, anchor_at)
    for item in prior_interest_items or ():
        prev = item.get('previous_sessions') if isinstance(item, dict) and 'previous_sessions' in item else item
        if prev and prev.get('event_time_utc') is not None:
            read_at = max(read_at, _time(prev['event_time_utc']))
    return read_at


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


# Recovery validation stays local to serving; feature reads use the shared package.
def _client(redis, replay_run_id):
    db = feature_database(replay_run_id)
    client = redis[db] if isinstance(redis, dict) else redis
    if int(client.connection_pool.connection_kwargs.get('db', 0)) != db:
        raise ValueError(f'Use a dedicated Redis connection fixed to database {db}')
    return client


async def check_redis_recovery_ready(redis, *, replay_run_id):
    """Validate contract 4.1 in the selected DB and return the Redis process ID.

    Never cache this marker: an RDB can contain a previous process's approval.
    MULTI/EXEC keeps the marker and INFO on one server execution.
    """
    identity, _ = await read_verified_hashes(redis, (), replay_run_id=replay_run_id)
    return identity


async def read_verified_hashes(redis, keys, *, replay_run_id):
    """Read recovery identity and purchase hashes atomically from the same process."""
    redis = _client(redis, replay_run_id)
    try:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.info('server').hgetall('rec:redis:recovered')
            for key in keys:
                pipe.hgetall(key)
            info, marker, *rows = await pipe.execute()
    except ResponseError as exc:
        if 'WRONGTYPE' in str(exc):
            raise RedisNotReadyError('Recovery marker must be a hash') from exc
        raise OnlineFeatureReadError('Recovery verification lookup failed') from exc
    except RedisError as exc:
        raise OnlineFeatureReadError('Recovery verification lookup failed') from exc
    return _recovery_identity(info, marker, replay_run_id), rows


def _validate_checked_at(stamp):
    try:
        if not isinstance(stamp, str) or 'T' not in stamp:
            raise ValueError('Expected an ISO-8601 timestamp')
        checked = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        if checked.utcoffset() != timedelta(0):
            raise ValueError('Expected a UTC timestamp')
    except (ValueError, OverflowError) as exc:
        raise RedisNotReadyError('Recovery timestamp is not valid UTC') from exc


def _recovery_identity(info, marker, replay_run_id):
    fields = {'redis_run_id', 'checked_at', 'replay_run_id'}
    if not isinstance(marker, dict) or marker.keys() != fields:
        raise RedisNotReadyError('Recovery marker fields do not match contract 4.1')
    _validate_checked_at(marker['checked_at'])
    identity = info.get('run_id') if isinstance(info, dict) else None
    if not isinstance(identity, str) or not identity or marker['redis_run_id'] != identity:
        raise RedisNotReadyError('Recovery marker belongs to another Redis process')
    if marker['replay_run_id'] != (replay_run_id if replay_run_id is not None else ''):
        raise RedisNotReadyError('Recovery marker belongs to another replay run')
    return identity
