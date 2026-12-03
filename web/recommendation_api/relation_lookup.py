"""Read relation candidates for the bundle pinned at request start."""

import asyncio
from collections import OrderedDict
import logging
import os
import random
from time import monotonic, perf_counter
from types import MappingProxyType

from postgres_relations import PostgresRelationReader
from request_bundle import BundleUnavailable


logger = logging.getLogger("uvicorn.error")
_VERSION_STATE = (
    "SELECT state FROM rec.recommendation_relation_version WHERE retriever_version = %s"
)
_RELATION_CACHE = OrderedDict()
_RELATION_INFLIGHT = {}
_RELATION_CACHE_MAX = 512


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


async def read_neighbors_async(pool, bundle, source_item_ids, request_id):
    """Await checkout and one SELECT on the serving app's autocommit async pool."""
    started = perf_counter()
    ttl = _relation_cache_ttl()
    cache_key = (id(pool), bundle.version.retriever_version, tuple(sorted(set(source_item_ids))))
    if ttl > 0:
        entry = _RELATION_CACHE.get(cache_key)
        if entry is not None:
            expires_at, cached_neighbors = entry
            if monotonic() < expires_at:
                _RELATION_CACHE.move_to_end(cache_key)
                _log_lookup(request_id, bundle.version, cached_neighbors, started)
                return cached_neighbors
            _RELATION_CACHE.pop(cache_key, None)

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


def _log_lookup(request_id, version, neighbors, started):
    logger.info(
        "relation_lookup request_id=%s rec_model_version=%s retriever_version=%s "
        "sources=%d neighbor_rows=%d elapsed_ms=%.3f",
        request_id, version.rec_model_version, version.retriever_version, len(neighbors),
        sum(len(rows) for rows in neighbors.values()), (perf_counter() - started) * 1000,
    )
