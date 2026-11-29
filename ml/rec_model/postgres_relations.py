"""Read ready recommendation relations using a connection owned by the serving app."""

from contextlib import closing
from dataclasses import dataclass


@dataclass(frozen=True)
class PostgresRelationReader:
    """One relation version per request. Supply a psycopg-compatible connection."""

    connection: object
    version: str

    def __post_init__(self):
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError('A relation version is required')

    def get_many(self, item_ids):
        neighbors = {item_id: [] for item_id in item_ids}
        placeholders = ', '.join(['%s'] * len(neighbors)) or 'NULL'
        query = f"""
            SELECT n.source_item_id, n.neighbor_item_id, n.similarity
            FROM rec.item_neighbors AS n
            JOIN rec.recommendation_relation_versions AS v
              ON n.retriever_version = v.retriever_version

            WHERE v.retriever_version = %s AND v.state = 'ready' AND n.source_item_id IN ({placeholders})
            ORDER BY n.source_item_id, n.neighbor_rank
        """
        with closing(self.connection.cursor()) as cursor:
            cursor.execute(query, (self.version, *neighbors))
            rows = cursor.fetchall()
        for source_id, neighbor_id, similarity in rows:
            neighbors[source_id].append((neighbor_id, similarity))
        return neighbors
