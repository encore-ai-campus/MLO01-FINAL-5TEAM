import sqlite3
import unittest
from unittest.mock import Mock

from ml.rec_model.postgres_relations import PostgresRelationReader


class PostgresRelationsTest(unittest.TestCase):
    def setUp(self):
        # Exercise the join and ordering locally, translating only the driver placeholder.
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            ATTACH DATABASE ':memory:' AS rec;
            CREATE TABLE rec.recommendation_relation_versions (retriever_version TEXT, state TEXT);
            CREATE TABLE rec.item_neighbors (retriever_version TEXT, source_item_id INT,
                neighbor_item_id INT, similarity REAL, neighbor_rank INT);
            INSERT INTO rec.recommendation_relation_versions VALUES
                ('v1','ready'), ('v2','ready'), ('v3','loading'), ('v4','failed');
            INSERT INTO rec.item_neighbors VALUES
                ('v1', 10, 12, 0.3, 2), ('v1', 10, 11, 0.8, 1),
                ('v2', 10, 13, 0.9, 1), ('v3', 10, 14, 0.7, 1);
        """)
        self.conn = Mock()
        def cursor():
            raw = db.cursor()
            proxy = Mock(wraps=raw)
            proxy.execute.side_effect = lambda sql, params: raw.execute(sql.replace('%s', '?'), params)
            return proxy
        self.conn.cursor.side_effect = cursor

    def test_order_version_and_absent_items(self):
        reader = PostgresRelationReader(self.conn, 'v1')
        self.assertEqual(reader.get_many([20, 10, 10]), {10: [(11, 0.8), (12, 0.3)], 20: []})
        self.conn.cursor.assert_called_once()
        self.assertEqual(reader.get_many([20]), {20: []})
        self.assertEqual(reader.get_many([]), {})
        self.assertEqual(PostgresRelationReader(self.conn, 'v2').get_many([10]), {10: [(13, 0.9)]})

    def test_unavailable_version_returns_no_neighbors_for_fallback(self):
        for version in ('unknown', 'v3', 'v4'):
            for items in ([10], []):
                with self.subTest(version=version, items=items):
                    self.assertEqual(PostgresRelationReader(self.conn, version).get_many(items),
                                     {item: [] for item in items})
