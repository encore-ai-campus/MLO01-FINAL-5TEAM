"""Read one recommendation's online inputs from the DE feature store."""

import asyncio
import json
import logging
import math
from datetime import datetime, timedelta, timezone

from redis.exceptions import RedisError, WatchError

from online_features import (
    OnlineFeatureReadError,
    OnlineFeatureValueError,
    RedisNotReadyError,
    build_team_prior_interest,
    check_redis_recovery_ready,
    compute_feature_read_at,
    is_action_applied,
    is_redis_timeout,
    parse_session_events,
    read_current_session,
    read_session_features,
)
from serving_tasks import FallbackReason, PersonalizationSkipped
from pg_retry import request_deadline


logger = logging.getLogger('uvicorn.error')


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('Expected a timezone-aware timestamp')
    return value.astimezone(timezone.utc)


def _number(value, minimum, maximum):
    if type(value) is not int and not (isinstance(value, str) and value.isascii() and value.isdecimal()):
        raise ValueError('Expected an unsigned decimal integer')
    number = int(value)
    if not minimum <= number <= maximum:
        raise ValueError('Integer out of range')
    return number


def _product_id(value):
    return _number(value, 1, 2**63 - 1)


def _parse_position(value):
    run, partition, offset = value.rsplit(':', 2)
    if not run:
        raise ValueError('Missing writer run')
    return {'run_id': run, 'partition': _number(partition, 0, 2**31 - 1),
            'offset': _number(offset, 0, 2**63 - 1)}


def _store_clock(payload):
    status = payload.get('replay_status')
    run = payload.get('replay_run_id')
    if status == 'no_replay' and run in (None, '') and payload.get('source') != 'replay':
        # Django may also pass the actual UTC time fixed at web request entry.
        at = payload.get('replay_at')
        return 1, None, _utc(at) if at is not None else datetime.now(timezone.utc)
    if status in ('replaying', 'operator_paused') and isinstance(run, str) and run.strip():
        return 0, run, _utc(payload['replay_at'])
    raise PersonalizationSkipped(FallbackReason.CLOCK_UNAVAILABLE)


def _valid_ack_position(ack, run):
    return (
        isinstance(ack, dict)
        and 'run_id' in ack
        and ack['run_id'] == run
        and type(ack.get('partition')) is int
        and 0 <= ack['partition'] < 2**31
        and type(ack.get('offset')) is int
        and 0 <= ack['offset'] < 2**63
    )


def _message_key(payload, run):
    if payload.get('source') == 'replay':
        key = payload.get('user_id')
        if not isinstance(key, str) or not key.isascii() or not key.isdecimal():
            raise PersonalizationSkipped(FallbackReason.NO_SESSION)
        if payload.get('pending') not in (None, False):
            raise PersonalizationSkipped(FallbackReason.ACTION_PENDING)
        ack = payload.get('last_action_position')
        if ack is not None and not _valid_ack_position(ack, run):
            raise PersonalizationSkipped(FallbackReason.ACTION_NOT_APPLIED)
        return key
    key = payload.get('raw_session_id')
    if not isinstance(key, str) or not key.strip():
        raise PersonalizationSkipped(FallbackReason.NO_SESSION)
    if payload.get('pending') is not False:
        raise PersonalizationSkipped(FallbackReason.ACTION_PENDING)
    ack = payload.get('last_action_position')
    if not _valid_ack_position(ack, run):
        raise PersonalizationSkipped(FallbackReason.ACTION_NOT_APPLIED)
    return key


def _position(current, payload, run):
    position = current['processed_position']
    if not isinstance(position, dict):
        raise PersonalizationSkipped(FallbackReason.ACTION_NOT_APPLIED)
    # The live Kafka ACK has no replay run. DE serializes its required --run-id
    # even in the isolated live DB. Use that DB's observed writer ID for comparison.
    writer = position['run_id']
    if (not isinstance(writer, str) or not writer or (run is not None and run != writer)
            or not 0 <= position['partition'] < 2**31
            or not 0 <= position['offset'] < 2**63):
        raise PersonalizationSkipped(FallbackReason.ACTION_NOT_APPLIED)
    raw_ack = payload.get('last_action_position')
    if raw_ack is None:
        if payload.get('source') == 'replay':
            return position
        raise PersonalizationSkipped(FallbackReason.ACTION_NOT_APPLIED)
    ack = {**raw_ack, 'run_id': writer}
    if not is_action_applied(position, ack):
        raise PersonalizationSkipped(FallbackReason.ACTION_NOT_APPLIED)
    return position


def _request_events(payload, user, raw_events):
    events = parse_session_events(raw_events)
    if payload.get('source', 'web') == 'web':
        # Login can expire or change without rotating the browser session.
        # Keep browser actions, never the account history of another login.
        for event in events:
            if event['user_id'] != user:
                event['user_id'] = None
    return events


def _interest_day_keys(user, at):
    if user is None:
        return {}
    days = (at.date() - timedelta(days=1), at.date())
    return {day.isoformat(): f'rec:feat:user:{user}:interest_day:{day.isoformat()}' for day in days}


async def _read_consistent(store, payload, key, user, run, at, definition):
    current = await read_current_session(store, key, replay_run_id=run)
    if not current or not current['session_id']:
        raise PersonalizationSkipped(FallbackReason.NO_SESSION)
    sid = current['session_id']
    pos = _position(current, payload, run)
    is_replay = payload.get('source') == 'replay'
    raw_session_arg = None if is_replay else key
    current_key = f'rec:feat:current_session:{key}'
    session_key = f'rec:feat:session:{sid}'
    events_key = session_key + ':events'
    watch_keys = [current_key, session_key, events_key]
    if raw_session_arg is not None:
        watch_keys.append(f'rec:feat:browser:{raw_session_arg}:purchased')
    # Watch both days and the session in a single round trip. If the last
    # accepted action has a different owner, discard the entire first read
    # and its watches before reading the new owner's snapshot.
    request_user = user
    for attempt in range(2):
        day_keys = _interest_day_keys(user, at)
        async with store.pipeline(transaction=True) as guard:
            await guard.watch(*watch_keys, *day_keys.values())
            features = await read_session_features(
                store, sid, user, definition, at.isoformat(),
                replay_run_id=run, raw_session_id=raw_session_arg,
            )
            events = _request_events(payload, request_user, features['current_events'])
            if events and events[-1]['user_id'] != user:
                if attempt:
                    raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED)
                user = events[-1]['user_id']
                continue
            guard.multi()
            guard.hmget(current_key, 'session_id', 'processed_position', 'last_accepted_at')
            selected_days = (features['today_interest'] or {}).get('revisions', {})
            for day in selected_days:
                guard.hget(day_keys[day], f"pos:{pos['run_id']}:{pos['partition']}")
            last, *day_offsets = await guard.execute()
            break
    stamp = f"{pos['run_id']}:{pos['partition']}:{pos['offset']}"
    if last != [sid, stamp, current['last_accepted_at']]:
        raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED)
    ack_offset = (payload.get('last_action_position') or pos)['offset']
    if any(_number(offset, 0, 2**63 - 1) > ack_offset for offset in day_offsets if offset is not None):
        raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED)
    if not events:
        logger.warning('online_session_empty_events session_id=%s raw_session_id=%s', sid, key)
        raise PersonalizationSkipped(FallbackReason.EMPTY_SESSION_EVENTS)
    return current, features, events


def _current_events(state, session, current, at, ack, raw_events=None):
    if not session:
        raise PersonalizationSkipped(FallbackReason.SESSION_FEATURES_UNAVAILABLE)
    sid, position = current['session_id'], current['processed_position']
    revision = _parse_position(session['feature_revision'])
    if (revision['run_id'] != position['run_id'] or revision['partition'] != position['partition']
            or revision['offset'] > ack['offset']):
        raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED)
    if state is not None and (
        _number(state['origin_partition'], 0, 2**31 - 1) != revision['partition']
        or _number(state['origin_offset'], 0, 2**63 - 1) != revision['offset']
    ):
        # Dropped or duplicate records may advance the checkpoint alone. A newer
        # accepted action would anchor ranking to a different browser request.
        raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED)

    values = session['features']
    if raw_events:
        events = list(raw_events)
    elif state and state.get('history'):
        raw_slice = []
        started = False
        for item in state['history']:
            if item['session_start_event_id'] != sid:
                if started:
                    raise OnlineFeatureValueError('Invalid session history boundary')
                continue
            started = True
            raw_slice.append(item)
        events = parse_session_events(raw_slice)
    else:
        raise PersonalizationSkipped(FallbackReason.EMPTY_SESSION_EVENTS)

    if values['session_start_event_id'] != sid or values['last_event_id'] != events[-1]['event_id']:
        raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED)
    # Spark's session ID is the first accepted event ID. A truncated sequence
    # would change counts, the session start time and repeated-product features.
    if events[0]['event_id'] != sid:
        raise PersonalizationSkipped(FallbackReason.INCOMPLETE_SESSION_HISTORY)
    # DE's event_count is cumulative across sessions on this message key.
    count = values.get('event_count')
    if count is not None and _number(count, 0, 2**63 - 1) < len(events):
        raise PersonalizationSkipped(FallbackReason.INCOMPLETE_SESSION_HISTORY)
    return events


def _browser_purchases(state, at):
    # PR #136 writes browser purchases to the Kafka message key's raw state.
    # Its per-user purchase hash is only updated for authenticated users.
    cutoff = (at - timedelta(days=30)).timestamp()
    end = at.timestamp()
    purchases = set()
    for item, seconds in state['purchases'].items():
        if type(seconds) not in (int, float) or not math.isfinite(seconds):
            raise ValueError('Invalid browser purchase timestamp')
        if cutoff < seconds <= end:
            purchases.add(_product_id(item))
    return sorted(purchases)


def _user_purchases(history, position, ack):
    if history is None:
        return []
    if history['items'] and not history['last_positions']:
        raise ValueError('Missing user purchase checkpoint')
    for partition, checkpoint in history['last_positions'].items():
        if (checkpoint['run_id'] != position['run_id'] or checkpoint['partition'] != partition
                or not 0 <= partition < 2**31 or not 0 <= checkpoint['offset'] < 2**63):
            raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED)
        # A failed DE write can update purchases before advancing the session.
        # Other partitions have no comparable offset on this browser request.
        if partition == position['partition'] and checkpoint['offset'] > ack['offset']:
            raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED)
    return sorted(_product_id(item) for item in history['items'])


def _build_snapshot(payload, current, result, history, user, run, at, *, events=None):
    session = result['session']
    ack = payload.get('last_action_position') or current['processed_position']
    if events is None:
        events = _request_events(payload, user, result['current_events'])
    events = _current_events(history, session, current, at, ack, raw_events=events)
    anchor = events[-1]
    effective_user = anchor.get('user_id') or None
    if payload.get('source') == 'replay' and effective_user != user:
        raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED)
    product = payload.get('current_product_id')
    if product is not None:
        product = _product_id(product)
    if payload.get('page') == 'detail' and (product is None or product != anchor['product_id']):
        raise PersonalizationSkipped(FallbackReason.ACTION_NOT_APPLIED)
    prior = [
        {**item['previous_sessions'], 'product_id': _product_id(item['product_id'])}
        for item in result['interest_products'] if effective_user is not None and item['previous_sessions']
    ]
    read_at = compute_feature_read_at(at, anchor, prior)
    if any(_utc(session[field]) > read_at for field in ('as_of', 'available_at') if session.get(field)):
        raise PersonalizationSkipped(FallbackReason.SESSION_FEATURES_UNAVAILABLE)
    tail_at = _utc(anchor['event_time'])
    as_of_values = (current['last_accepted_at'], history.get('event_time') if history else None, session['as_of'])
    if any(_utc(source_at) != tail_at for source_at in as_of_values if source_at is not None):
        raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED)
    user_history = result['purchase_history'] if effective_user is not None else None
    user_purchases = _user_purchases(user_history, current['processed_position'], ack)
    browser_purchases = _user_purchases(
        result['browser_purchase_history'], current['processed_position'], ack,
    )
    excluded = set(user_purchases) | set(browser_purchases)
    if payload.get('page', 'home') == 'home' and anchor['event_type'] == 'purchase':
        excluded.update(event['product_id'] for event in events if event['event_type'] == 'purchase')
    team_prior = build_team_prior_interest(anchor, prior, read_at)
    return {
        'session_id': current['session_id'],
        'raw_session_id': payload.get('raw_session_id') or anchor.get('raw_session_id') or '',
        'user_id': effective_user,
        'current_events': events, 'anchor_event': anchor, 'prior_interest': prior,
        'team_prior_interest': team_prior, 'feature_read_at': read_at,
        'session_features': session['features'],
        'recent_viewed_products': session['recent_viewed_products'], 'interest_products': result['interest_products'],
        'processed_position': current['processed_position'], 'feature_revision': session['feature_revision'],
        'as_of': session['as_of'], 'available_at': session['available_at'],
        'user_batch': result['user_batch'] if effective_user is not None else None,
        'recent_interest': result['recent_interest'] if effective_user is not None else None,
        'today_interest': result['today_interest'] if effective_user is not None else None,
        'user_purchases': user_purchases,
        'browser_purchases': browser_purchases, 'excluded_ids': sorted(excluded),
        'user_purchase_positions': user_history['last_positions'] if user_history else {},
        'page': payload.get('page') or 'home', 'current_product_id': product, 'category_key': payload.get('category_key'),
        'replay_status': payload['replay_status'], 'replay_run_id': run, 'replay_at': at,
    }


async def read_session_inputs(request, payload, bundle):
    """Return a verified snapshot for #180, or let the API serve its fallback."""
    try:
        db, run, at = _store_clock(payload)
        key = _message_key(payload, run)
        user = payload.get('user_id') or None
        store = request.app.state.online_stores[db]
        definition = request.app.state.feature_definition_version
        deadline = request_deadline(request, getattr(request.app.state, 'request_timeout', 4.5))
        async with asyncio.timeout_at(deadline):
            identity = await check_redis_recovery_ready(store, replay_run_id=run)
            for attempt in range(2):
                try:
                    current, features, events = await _read_consistent(store, payload, key, user, run, at, definition)
                    # A reconnect during the reads must not approve a mixed snapshot.
                    if await check_redis_recovery_ready(store, replay_run_id=run) != identity:
                        raise RedisNotReadyError('Redis restarted during the session read')
                    snapshot = _build_snapshot(payload, current, features, None, user, run, at, events=events)
                    return {**snapshot, 'redis_run_id': identity}
                except WatchError:
                    if attempt:
                        raise PersonalizationSkipped(FallbackReason.SESSION_CHANGED) from None
    except RedisNotReadyError as exc:
        raise PersonalizationSkipped(FallbackReason.REDIS_NOT_READY) from exc
    except TimeoutError:
        raise
    except OnlineFeatureValueError as exc:
        logger.warning('online_feature_value_error error=%s', exc)
        raise PersonalizationSkipped(FallbackReason.INVALID_SESSION_FEATURES) from exc
    except (OnlineFeatureReadError, RedisError, OSError) as exc:
        reason = FallbackReason.REDIS_TIMEOUT if is_redis_timeout(exc) else FallbackReason.FEATURE_STORE_UNAVAILABLE
        raise PersonalizationSkipped(reason) from exc
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, IndexError) as exc:
        logger.warning('invalid_session_features error=%s', type(exc).__name__)
        raise PersonalizationSkipped(FallbackReason.INVALID_SESSION_FEATURES) from exc


def interest_item_ids(snapshot):
    """Fetch relation rows once for every current and previous-session input."""
    current = (event['product_id'] for event in snapshot['current_events'])
    previous = (item['product_id'] for item in snapshot['prior_interest'])
    return list(dict.fromkeys([*current, *previous]))
