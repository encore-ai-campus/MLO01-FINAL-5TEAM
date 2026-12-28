"""Read relation candidates for the bundle pinned at request start."""

import asyncio
from collections import OrderedDict
import logging
import os
import random
from time import monotonic, perf_counter
from types import MappingProxyType
from weakref import WeakKeyDictionary

from postgres_relations import PostgresRelationReader
from request_bundle import BundleUnavailable


logger = logging.getLogger("uvicorn.error")
_VERSION_STATE = (
    "SELECT state FROM rec.recommendation_relation_version WHERE retriever_version = %s"
)
_RELATION_CACHE = OrderedDict()
_RELATION_INFLIGHT = {}
_RELATION_CACHE_MAX = 512
_HOT_RELATIONS = WeakKeyDictionary()
# October view counts, descending. No observations from the November replay.
_HOT_DEFAULTS = (
    "1004856,1004767,1005115,1004249,1004833,1005105,1004870,1002544,4804056,5100816,"
    "1004741,1004836,1004873,1004739,1005160,1002524,1004785,1002633,1004750,1005100"
)


async def warm_detail_relations(pool, version):
    """Keep one bounded, immutable set of neighbors per pool and ready version."""
    configured = os.getenv("REC_HOT_PRODUCT_IDS", _HOT_DEFAULTS)
    if not configured.strip() or _relation_cache_ttl() <= 0:
        _HOT_RELATIONS.pop(pool, None)
        return
    ids = list(dict.fromkeys(int(item) for item in configured.split(",")))
    if len(ids) > 100 or not all(0 < item < 2**63 for item in ids):
        raise ValueError("Expected at most 100 positive bigint product IDs")
    key = version.retriever_version
    async with pool.connection() as conn:
        rows = await PostgresRelationReader(conn, key).get_many_async(ids)
    hot = {pid: MappingProxyType({pid: tuple(rows[pid])}) for pid in ids if rows.get(pid)}
    _HOT_RELATIONS[pool] = (key, hot)
    logger.info("relation_warm version=%s targets=%d loaded=%d", key, len(ids), len(hot))


def _relation_cache_ttl():
    ttl = float(os.getenv("REC_RELATION_CACHE_TTL_S", "5.0"))
    return ttl if ttl > 0 else 0.0


def _require_ready_row(row):
    if row != ("ready",):
        raise BundleUnavailable("Relation version is unavailable")


def require_ready(connection, version):
    with connection.cursor() as cursor:
        cursor.execute(_VERSION_STATE, (version,))
        _require_ready_row(cursor.fetchone())


async def require_ready_async(connection, version):
    async with connection.cursor() as cursor:
        await cursor.execute(_VERSION_STATE, (version,))
        _require_ready_row(await cursor.fetchone())


def read_neighbors(pool, bundle, source_item_ids, request_id):
    """Synchronous entry point for callers that own a blocking pool."""
    started = perf_counter()
    with pool.connection() as connection:
        reader = PostgresRelationReader(connection, bundle.version.retriever_version)
        neighbors = reader.get_many(source_item_ids)
    _log_lookup(request_id, bundle.version, neighbors, started)
    return neighbors


def _preloaded(pool, key):
    if len(key[2]) != 1:
        return None
    try:
        version, hot = _HOT_RELATIONS.get(pool, (None, {}))
    except TypeError:
        # Some lightweight connection adapters do not support weak references.
        return None
    return hot.get(key[2][0]) if version == key[1] else None


def _cached_neighbors(pool, key):
    cached = _preloaded(pool, key)
    if cached is not None:
        return cached, "preloaded"
    entry = _RELATION_CACHE.get(key)
    if entry is not None:
        expires_at, cached = entry
        if monotonic() < expires_at:
            _RELATION_CACHE.move_to_end(key)
            return cached, "hit"
        _RELATION_CACHE.pop(key, None)
    return None, "miss"


async def read_neighbors_async(pool, bundle, source_item_ids, request_id):
    """Await checkout and one SELECT on the serving app's autocommit async pool."""
    started = perf_counter()
    ttl = _relation_cache_ttl()
    cache_key = (id(pool), bundle.version.retriever_version, tuple(sorted(set(source_item_ids))))
    if ttl > 0:
        cached, source = _cached_neighbors(pool, cache_key)
        if cached is not None:
            _log_lookup(request_id, bundle.version, cached, started, source)
            return cached

    shared = _RELATION_INFLIGHT.get(cache_key)
    if shared is None:
        task = asyncio.create_task(_fetch_neighbors(pool, bundle, source_item_ids, cache_key, ttl))
        shared = {'task': task, 'waiters': 0}
        _RELATION_INFLIGHT[cache_key] = shared

        def finished(done):
            if _RELATION_INFLIGHT.get(cache_key) is shared:
                _RELATION_INFLIGHT.pop(cache_key, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
    task = shared['task']
    shared['waiters'] += 1
    try:
        neighbors = await asyncio.shield(task)
    finally:
        shared['waiters'] -= 1
        if shared['waiters'] == 0 and not task.done():
            task.cancel()
            if _RELATION_INFLIGHT.get(cache_key) is shared:
                _RELATION_INFLIGHT.pop(cache_key, None)
    _log_lookup(request_id, bundle.version, neighbors, started)
    return neighbors


async def _fetch_neighbors(pool, bundle, source_item_ids, cache_key, ttl):
    async with pool.connection() as connection:
        reader = PostgresRelationReader(connection, bundle.version.retriever_version)
        raw_neighbors = await reader.get_many_async(source_item_ids)
    neighbors = MappingProxyType({k: tuple(v) for k, v in raw_neighbors.items()})
    if ttl > 0:
        jitter = ttl * (0.9 + 0.2 * random.random())
        _RELATION_CACHE[cache_key] = (monotonic() + jitter, neighbors)
        _RELATION_CACHE.move_to_end(cache_key)
        while len(_RELATION_CACHE) > _RELATION_CACHE_MAX:
            _RELATION_CACHE.popitem(last=False)
    return neighbors


def _log_lookup(request_id, version, neighbors, started, cache="miss"):
    logger.info(
        "relation_lookup request_id=%s rec_model_version=%s retriever_version=%s "
        "sources=%d neighbor_rows=%d elapsed_ms=%.3f cache=%s",
        request_id, version.rec_model_version, version.retriever_version, len(neighbors),
        sum(len(rows) for rows in neighbors.values()), (perf_counter() - started) * 1000, cache,
    )
