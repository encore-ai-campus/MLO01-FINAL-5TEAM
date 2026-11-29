import csv
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from unittest.mock import patch

from ml.rec_model.load_postgres_relations import COLUMNS, load_relations
from ml.rec_model.postgres_relations import PostgresRelationReader


@unittest.skipUnless(os.environ.get('REC_POSTGRES_TEST_DSN'), 'Requires an isolated PostgreSQL test database')
class PostgresRelationImportTest(unittest.TestCase):
    def setUp(self):
        from psycopg import connect, sql

        from psycopg.conninfo import make_conninfo
        dsn = os.environ['REC_POSTGRES_TEST_DSN']
        admin = self.enterContext(connect(dsn, autocommit=True))
        name = 'relation_test_' + uuid4().hex
        identifier = sql.Identifier(name)
        admin.execute(sql.SQL('CREATE DATABASE {}').format(identifier))
        self.addCleanup(admin.execute, sql.SQL('DROP DATABASE {}').format(identifier))
        self.connection = self.enterContext(connect(make_conninfo(dsn, dbname=name), autocommit=True))
        self.connection.execute((Path(__file__).resolve().parents[1] / 'sql' / 'postgres.sql').read_text('utf-8'))
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def bundle(self, filename, version, rows, *, expected=None, digest=None):
        path = self.root / filename
        path.mkdir()
        data = path / 'item_neighbors.csv'
        with data.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(COLUMNS.split(','))
            writer.writerows((version, *row) for row in rows)
        neighbors = {}
        for source, neighbor, score, rank in sorted(rows, key=lambda row: (row[0], row[3])):
            neighbors.setdefault(str(source), []).append([neighbor, score])
        source_json = json.dumps(neighbors).encode()
        (path / 'neighbors.json').write_bytes(source_json)
        csv_sha = digest or sha256(data.read_bytes()).hexdigest()
        size = len(rows) if expected is None else expected
        common = dict(bundle_version='bundle-' + version, retriever_version=version, relation_rows=size,
                      event_db_sha256='e' * 64)
        (path / 'manifest.json').write_text(json.dumps({
            **common, 'data_version': 'a' * 64,
            'checksums': {'item_neighbors.csv': csv_sha, 'neighbors.json': sha256(source_json).hexdigest()},
            'retriever_snapshots': [{'version': version, 'cutoff_ts': 1572566400}],
        }), encoding='utf-8')
        (path / 'export_report.json').write_text(json.dumps({
            **common, 'cutoff': '2019-11-01T00:00:00Z', 'relation_csv_sha256': csv_sha, 'manifest_sha256': 'a' * 64,
            'support': {'newest_event_ts': 1572566396, 'cutoff_ts': 1572566400, 'relations': size},
        }), encoding='utf-8')
        return path

    def test_verified_sorted_batch_and_idempotent_reload(self):
        bundle = self.bundle('normal', 'v1', [(10, 12, 0.3, 2), (10, 11, 0.8, 1), (20, 22, 0.4, 1)])
        report = load_relations(self.connection, bundle)
        self.assertEqual(report['train_cutoff_time_utc'], '2019-10-31T23:59:56+00:00')
        self.assertEqual(report['data_cutoff_utc'], '2019-11-01T00:00:00+00:00')
        self.assertTrue(report['json_batch_matches'])
        self.assertEqual(self.connection.execute(
            'SELECT train_cutoff_time_utc FROM rec.recommendation_relation_versions WHERE retriever_version=%s',
            ('v1',)).fetchone()[0].timestamp(), 1572566396)
        self.assertEqual(report['relation_rows'], 3)
        self.assertEqual(report['sample_neighbor_rows'], 3)
        self.assertFalse(report['reused_ready_version'])
        self.assertEqual(PostgresRelationReader(self.connection, 'v1').get_many([20, 10, 99]), {
            20: [(22, 0.4)], 10: [(11, 0.8), (12, 0.3)], 99: [],
        })
        self.assertTrue(load_relations(self.connection, bundle)['reused_ready_version'])

    def test_bad_hash_or_row_count_leaves_ready_version_unchanged(self):
        rows = [(10, 11, 0.8, 1)]
        load_relations(self.connection, self.bundle('good', 'v1', rows))
        for name, opts, expected_error in (
            ('bad-hash', {'digest': '0' * 64}, 'SHA-256'),
            ('bad-count', {'expected': 2}, 'row count'),
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, expected_error):
                    load_relations(self.connection, self.bundle(name, 'v2', rows, **opts))
                self.assert_unavailable('v2')
                self.assertEqual(PostgresRelationReader(self.connection, 'v1').get_many([10]), {10: [(11, 0.8)]})

    def test_same_version_different_content_is_rejected(self):
        load_relations(self.connection, self.bundle('good', 'v1', [(10, 11, 0.8, 1)]))
        conflicting = self.bundle('different', 'v1', [(10, 12, 0.9, 1)])
        with self.assertRaisesRegex(ValueError, 'different metadata'):
            load_relations(self.connection, conflicting)
        self.assertEqual(PostgresRelationReader(self.connection, 'v1').get_many([10]), {10: [(11, 0.8)]})

    def test_batch_mismatch_rolls_back_stored_rows_and_ready_state(self):
        load_relations(self.connection, self.bundle('good', 'v1', [(10, 11, 0.8, 1)]))
        pending = self.bundle('mismatch', 'v2', [(10, 12, 0.9, 1)])
        with patch.object(PostgresRelationReader, 'get_many', return_value={10: []}):
            with self.assertRaisesRegex(ValueError, 'Sample batch lookup differs'):
                load_relations(self.connection, pending)
        self.assert_unavailable('v2')
        self.assertEqual(PostgresRelationReader(self.connection, 'v1').get_many([10]), {10: [(11, 0.8)]})
        self.assertFalse(load_relations(self.connection, pending)['reused_ready_version'])

    def test_bad_json_cannot_publish_or_demote_ready_version(self):
        bundle = self.bundle('good', 'v1', [(10, 11, .8, 1)])
        load_relations(self.connection, bundle)
        (bundle / 'neighbors.json').write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'JSON SHA-256'):
            load_relations(self.connection, bundle)
        self.assertEqual(PostgresRelationReader(self.connection, 'v1').get_many([10]), {10: [(11, .8)]})
        bad = self.bundle('bad', 'v2', [(10, 12, .4, 1)])
        (bad / 'neighbors.json').write_bytes(b'{}')
        manifest = json.loads((bad / 'manifest.json').read_bytes())
        manifest['checksums']['neighbors.json'] = sha256(b'{}').hexdigest()
        (bad / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'JSON sample'):
            load_relations(self.connection, bad)
        self.assert_unavailable('v2')

    def assert_unavailable(self, version):
        self.assertEqual(PostgresRelationReader(self.connection, version).get_many([10]), {10: []})
        self.assertEqual(self.connection.execute(
            'SELECT state FROM rec.recommendation_relation_versions WHERE retriever_version=%s',
            (version,)).fetchone(), ('failed',))
        self.assertEqual(self.connection.execute(
            'SELECT count(*) FROM rec.item_neighbors WHERE retriever_version = %s', (version,),
        ).fetchone(), (0,))
