"""Shared interest ownership rules for offline reconstruction and online reads."""
from datetime import datetime, timezone

DAY = 86400
BASE_ITEMS = 20
EXTRA_ITEMS = 10
MIN_VIEWS = 2


def seconds(value):
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.tzinfo is None:
        raise ValueError('Interest times must be timezone-aware')
    return value.timestamp()


def merge_interest(left, right):
    if left is None:
        return dict(right)
    latest = max((left, right), key=lambda item: (item['order'][0], int(item['order'][1]), int(item['order'][2])))
    return {**latest, 'views': left['views'] + right['views'], 'carted': left['carted'] or right['carted']}


def split_interest(snapshots, session_id):
    products = {}
    for snapshot in snapshots:
        for product, sessions in snapshot.items():
            totals = products.setdefault(str(product), {'current_session': None, 'previous_sessions': None})
            for owner, item in sessions.items():
                key = 'current_session' if owner == session_id else 'previous_sessions'
                totals[key] = merge_interest(totals[key], item)
    return [{'product_id': product, **{name: ({k: v for k, v in item.items() if k != 'order'} if item else None)
                                      for name, item in splits.items()}} for product, splits in products.items()]


def portions(events, *, cutoff=None):
    events = list(events)
    last = {}
    for event in events:
        last[event['session_id']] = max(last.get(event['session_id'], float('-inf')), event['at'])
    result = {}
    for event in events:
        if event['event_type'] not in ('view', 'cart'):
            continue
        owner = event['session_id']
        if cutoff is not None and last[owner] < cutoff - 1800:
            owner = ''
        product = str(event['product_id'])
        at = datetime.fromtimestamp(event['at'], timezone.utc).isoformat(timespec='microseconds')
        contribution = {'views': int(event['event_type'] == 'view'), 'carted': event['event_type'] == 'cart',
                        'event_type': event['event_type'], 'event_time_utc': at,
                        'order': [at, event.get('partition', 0), str(event['offset'])]}
        owners = result.setdefault(product, {})
        owners[owner] = merge_interest(owners.get(owner), contribution)
    return result


def select_daily_products(snapshot):
    totals = {product: _total(owners) for product, owners in snapshot.items()}
    latest = sorted(totals, key=lambda product: (-seconds(totals[product]['event_time_utc']),
        -int(totals[product]['order'][1]), -int(totals[product]['order'][2]), product))
    extra = [p for p in latest[BASE_ITEMS:]
             if totals[p]['carted'] or totals[p]['views'] >= MIN_VIEWS][:EXTRA_ITEMS]
    return {p: snapshot[p] for p in latest[:BASE_ITEMS] + extra}


def _total(owners):
    total = None
    for value in owners.values():
        total = merge_interest(total, value)
    return total


def reconstruct_interest(events, *, user_id, session_id, cutoff, read_at):
    """Mirror a visible daily snapshot plus yesterday/today live portions; never recut."""
    if user_id is None:
        return []
    events = [e for e in events if e['user_id'] is not None and str(e['user_id']) == str(user_id) and e['at'] <= read_at]
    batched = [e for e in events if cutoff is not None and cutoff-7*DAY <= e['at'] < cutoff]
    live_from = read_at // DAY * DAY - DAY
    live = [e for e in events if e['at'] >= live_from and (cutoff is None or e['at'] >= cutoff)]
    daily = select_daily_products(portions(batched, cutoff=cutoff)) if cutoff is not None else {}
    return split_interest([daily, portions(live)], session_id)
