"""Read one pinned relation version and its candidates in one SQL snapshot."""

from contextlib import closing
from dataclasses import dataclass

from request_bundle import BundleUnavailable


# A ready version with no matching candidates produces one NULL-extended row.
# A missing or unready version produces no rows, including for an empty ID list.
_READY_NEIGHBORS = """
    SELECT n.source_item_id, n.neighbor_item_id, n.similarity
    FROM rec.recommendation_relation_version AS v
    LEFT JOIN rec.item_neighbor AS n
      ON n.retriever_version = v.retriever_version
     AND n.source_item_id = ANY(%s::bigint[])
    WHERE v.retriever_version = %s AND v.state = 'ready'
    ORDER BY n.source_item_id, n.neighbor_rank
"""


def _group_neighbors(source_ids, rows):
    if not rows:
        raise BundleUnavailable("Relation version is unavailable")
    neighbors = {source_id: [] for source_id in source_ids}
    for source_id, neighbor_id, similarity in rows:
        if source_id is not None:
            neighbors[source_id].append((neighbor_id, similarity))
    return neighbors


@dataclass(frozen=True)
class PostgresRelationReader:
    """One relation version per request. Supply a psycopg-compatible connection."""

    connection: object
    version: str

    def __post_init__(self):
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError('A relation version is required')

    def get_many(self, item_ids):
        source_ids = list(dict.fromkeys(item_ids))
        with closing(self.connection.cursor()) as cursor:
            cursor.execute(_READY_NEIGHBORS, (source_ids, self.version))
            rows = cursor.fetchall()
        return _group_neighbors(source_ids, rows)

    async def get_many_async(self, item_ids):
        source_ids = list(dict.fromkeys(item_ids))
        async with self.connection.cursor() as cursor:
            await cursor.execute(_READY_NEIGHBORS, (source_ids, self.version))
            rows = await cursor.fetchall()
        return _group_neighbors(source_ids, rows)
