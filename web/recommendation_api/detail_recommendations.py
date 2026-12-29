"""Read the current product's relation neighbors without waiting for a session event."""

from collections import OrderedDict
import json
from time import monotonic
from datetime import timedelta
from math import isfinite

from online_candidates import CandidateInputs
from online_features import read_verified_hashes
from online_session import _parse_position, _product_id, _store_clock, _utc
from relation_lookup import read_neighbors_async
from serving_metrics import measure_stage
from serving_tasks import FallbackReason, PersonalizationSkipped


async def _purchases(store, payload, at):
    keys = [f"rec:feat:browser:{payload['raw_session_id']}:purchased"]
    if payload.get('user_id'):
        keys.append(f"rec:feat:user:{payload['user_id']}:purchased")
    identity, rows = await read_verified_hashes(
        store, keys, replay_run_id=payload.get('replay_run_id') or None)
    marker = payload.get('last_purchase_position')
    if marker:
        if marker['run_id'] != payload.get('replay_run_id'):
            raise PersonalizationSkipped(FallbackReason.ACTION_NOT_APPLIED)
        positions = json.loads(rows[0].get('last_positions', '{}'))
        if not isinstance(positions, dict):
            raise ValueError('Invalid purchase positions')
        stored = positions.get(str(marker['partition']))
        if stored is not None and not isinstance(stored, str):
            raise ValueError('Invalid purchase position')
        position = _parse_position(stored) if stored else None
        if (position is None or position['partition'] != marker['partition']
                or position['offset'] < marker['offset']
                or (marker['run_id'] is not None and position['run_id'] != marker['run_id'])):
            raise PersonalizationSkipped(FallbackReason.ACTION_NOT_APPLIED)
    excluded = set(payload.get('excluded_ids', ()))
    for row in rows:
        if not row:
            continue
        items = json.loads(row['items'])
        if not isinstance(items, dict):
            raise ValueError('Invalid purchase history')
        for product, timestamp in items.items():
            if at - timedelta(days=30) < _utc(timestamp) <= at:
                excluded.add(_product_id(product))
    excluded.add(payload['current_product_id'])
    return identity, excluded


async def _catalog(request, product_ids, at):
    state = request.app.state
    cache = getattr(state, '_detail_catalog', None)
    if cache is None:
        cache = state._detail_catalog = OrderedDict()
    key = tuple(sorted(product_ids))
    now = monotonic()
    entry = cache.get(key)
    if entry is not None:
        expires, start, stop, rows = entry
        if now < expires and start <= at and (stop is None or at < stop):
            cache.move_to_end(key)
            return {pid: dict(row) for pid, row in rows.items()}
    rows, stop = await _catalog_window(state, key, at)
    cache[key] = (now + 5, at, stop, rows)
    cache.move_to_end(key)
    if len(cache) > 128:
        cache.popitem(last=False)
    return {pid: dict(row) for pid, row in rows.items()}


async def _catalog_window(state, product_ids, at):
    reader = getattr(state, 'read_candidate_inputs', None) or CandidateInputs()
    async with state.relation_pool.connection() as conn, conn.transaction(), conn.cursor() as cursor:
        await cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        observed, source, sequence = await reader._columns(cursor)
        await cursor.execute(f"""
            SELECT p.id, h.category_code, h.category_id, h.brand, NULLIF(h.price, 0)
            FROM unnest(%s::bigint[]) AS p(id)
            CROSS JOIN LATERAL (
                SELECT category_code, category_id, brand, price
                FROM catalog.product_history
                WHERE product_id = p.id AND {observed} <= %s
                ORDER BY {observed} DESC, {source} DESC, {sequence} DESC
                LIMIT 1
            ) AS h
        """, (list(product_ids), at))
        rows = {
            pid: {'item_id': str(pid), 'category_code': code,
                  'category_id': str(category) if category is not None else None,
                  'category': code or (str(category) if category is not None else 'unknown'),
                  'brand': brand, 'price': float(price) if price is not None and isfinite(price) else None}
            for pid, code, category, brand, price in await cursor.fetchall()
        }
        # Include absent candidates' first observation in the same read snapshot.
        await cursor.execute(f"""
            SELECT min(h.next_at)
            FROM unnest(%s::bigint[]) AS p(id)
            CROSS JOIN LATERAL (
                SELECT {observed} AS next_at FROM catalog.product_history
                WHERE product_id = p.id AND {observed} > %s
                ORDER BY {observed} LIMIT 1
            ) AS h
        """, (list(product_ids), at))
        return rows, (await cursor.fetchone())[0]


async def recommend_detail(request, bundle, payload):
    """Only an empty relation list permits popularity; dependency errors fail closed."""
    state = request.app.state
    db, _, at = _store_clock(payload)
    stores = getattr(state, 'online_stores', None) or getattr(state, 'screen_stores', {})
    store = stores.get(db)
    if store is None:
        raise PersonalizationSkipped(FallbackReason.FEATURE_STORE_UNAVAILABLE)
    with measure_stage(request, 'detail_purchases'):
        identity, excluded = await _purchases(store, payload, at)
    anchor = payload['current_product_id']
    with measure_stage(request, 'relations'):
        neighbors = (await read_neighbors_async(state.relation_pool, bundle, [anchor], request.state.request_id))[anchor]
    with measure_stage(request, 'detail_catalog'):
        catalog = await _catalog(request, {anchor, *(pid for pid, _ in neighbors)}, at)
    if anchor not in catalog:
        raise PersonalizationSkipped(FallbackReason.ANCHOR_PRODUCT_UNAVAILABLE)
    # A purchase may finish while SQL runs. Re-read exclusions before publishing.
    with measure_stage(request, 'detail_purchases'):
        latest_identity, latest = await _purchases(store, payload, at)
    excluded.update(latest)
    if latest_identity != identity:
        raise PersonalizationSkipped(FallbackReason.REDIS_NOT_READY)
    request.state.session_snapshot = {'excluded_ids': sorted(excluded)}
    if not neighbors:
        raise PersonalizationSkipped(FallbackReason.DETAIL_NO_NEIGHBORS)
    items = []
    seen = set(excluded)
    for pid, similarity in neighbors:
        if pid in seen or pid not in catalog:
            continue
        if not isfinite(similarity):
            raise ValueError('Invalid relation similarity')
        # Check the latest observation before ranking. A missing price must not revive an older one.
        price = catalog[pid].get('price')
        if type(price) not in (int, float) or not isfinite(price) or price <= 0:
            continue
        seen.add(pid)
        items.append({**catalog[pid], 'rank': len(items) + 1, 'score': float(similarity)})
        if len(items) >= payload.get('limit', 10):
            break
    state = request.state
    state.is_fallback = False
    state.ranking_mode = 'item_neighbors'
    state.candidate_count = len(neighbors)
    state.returned = len(items)
    return {
        'request_id': state.request_id, 'status': 'ok', 'is_fallback': False,
        'ranking_mode': 'item_neighbors', 'rec_model_version': bundle.version.rec_model_version,
        'retriever_version': bundle.version.retriever_version,
        'feature_revision': None, 'feature_as_of_at': None, 'feature_read_at': at,
        'interest_day_revisions': None, 'interest7d_as_of_at': None,
        'recommendations': [item['item_id'] for item in items], 'items': items,
    }
