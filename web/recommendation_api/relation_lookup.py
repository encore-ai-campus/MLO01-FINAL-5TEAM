"""Read relation candidates for the bundle pinned at request start."""

import logging
from time import perf_counter

from postgres_relations import PostgresRelationReader
from request_bundle import BundleUnavailable


logger = logging.getLogger("uvicorn.error")
_VERSION_STATE = (
    "SELECT state FROM rec.recommendation_relation_version WHERE retriever_version = %s"
)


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
    async with pool.connection() as connection:
        reader = PostgresRelationReader(connection, bundle.version.retriever_version)
        neighbors = await reader.get_many_async(source_item_ids)
    _log_lookup(request_id, bundle.version, neighbors, started)
    return neighbors


def _log_lookup(request_id, version, neighbors, started):
    logger.info(
        "relation_lookup request_id=%s rec_model_version=%s retriever_version=%s "
        "sources=%d neighbor_rows=%d elapsed_ms=%.3f",
        request_id, version.rec_model_version, version.retriever_version, len(neighbors),
        sum(len(rows) for rows in neighbors.values()), (perf_counter() - started) * 1000,
    )
