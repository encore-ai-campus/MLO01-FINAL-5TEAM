"""Load and verify one exported recommendation relation version in PostgreSQL."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from time import perf_counter

from ml.rec_model.postgres_relations import PostgresRelationReader
from ml.rec_model.relation_provenance import read_generation_report, relation_times


COLUMNS = 'retriever_version,source_item_id,neighbor_item_id,similarity,neighbor_rank'
STAGING = 'pg_temp.relation_import'
SAMPLE_LIMIT = 24


def load_relations(connection, bundle):
    """Commit a ready version only after exact checks. Use a dedicated, idle connection."""
    from psycopg.pq import TransactionStatus

    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError('Relation import requires an idle connection')
    bundle = Path(bundle)
    manifest = json.loads((bundle / 'manifest.json').read_text(encoding='utf-8'))
    version = manifest['retriever_version']
    expected = manifest['relation_rows']
    csv_sha = manifest['checksums']['item_neighbors.csv']
    checksums = manifest['checksums']
    if (not isinstance(version, str) or not version.strip() or type(expected) is not int or expected <= 0
            or any(not isinstance(checksums.get(k), str) or not re.fullmatch(r'[0-9a-f]{64}', checksums[k])
                   for k in ('item_neighbors.csv', 'neighbors.json'))):
        raise ValueError('Invalid relation export manifest')
    generation = read_generation_report(bundle)
    boundary, last_action = relation_times(manifest, generation)
    identity = (csv_sha, expected, last_action)
    started = perf_counter()
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("""
            INSERT INTO rec.recommendation_relation_versions
                (retriever_version, state, source_sha256, expected_rows, train_cutoff_time_utc)
            VALUES (%s, 'loading', %s, %s, %s) ON CONFLICT DO NOTHING
        """, (version, *identity))

    failure = None
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("""
            SELECT state, source_sha256, expected_rows, train_cutoff_time_utc
            FROM rec.recommendation_relation_versions WHERE retriever_version = %s FOR UPDATE
        """, (version,))
        state, *stored = cursor.fetchone()
        if state != 'failed' and tuple(stored) != identity:
            raise ValueError('Existing relation version has different metadata')
        reused = state == 'ready'
        try:
            with connection.transaction():  # roll back neighbors while preserving the version row lock
                sample, wanted, lookup_ms = _verify_rows(connection, cursor, bundle, version, identity,
                                                         checksums['neighbors.json'], reused)
        except Exception as exc:
            if reused:
                raise
            cursor.execute("""
                UPDATE rec.recommendation_relation_versions
                SET state = 'failed', source_sha256 = %s, expected_rows = %s, train_cutoff_time_utc = %s
                WHERE retriever_version = %s
            """, (*identity, version))
            failure = exc
    if failure is not None:
        raise failure

    return {
        'retriever_version': version, 'data_cutoff_utc': boundary.isoformat(),
        'train_cutoff_time_utc': last_action.isoformat(),
        'relation_rows': expected, 'relation_csv_sha256': csv_sha,
        'source_json_sha256': checksums['neighbors.json'], 'json_batch_matches': True,
        'sample_source_ids': sample, 'sample_neighbor_rows': sum(map(len, wanted.values())),
        'batch_lookup_ms': round(lookup_ms, 3), 'elapsed_seconds': round(perf_counter() - started, 3),
        'state': 'ready', 'reused_ready_version': reused,
        'verified_at_utc': datetime.now(timezone.utc).isoformat(),
    }


def _verify_rows(connection, cursor, bundle, version, identity, json_sha, reused):
    csv_sha, expected, last_action = identity
    cursor.execute('CREATE TEMP TABLE relation_import (LIKE rec.item_neighbors) ON COMMIT DROP')
    with (bundle / 'item_neighbors.csv').open('rb') as stream:
        header = stream.readline(4096)
        if header.rstrip(b'\r\n') != COLUMNS.encode('ascii'):
            raise ValueError('Unexpected relation CSV header')
        digest = sha256(header)
        with cursor.copy(f'COPY {STAGING} ({COLUMNS}) FROM STDIN (FORMAT csv)') as copy:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
                copy.write(chunk)
    if digest.hexdigest() != csv_sha:
        raise ValueError('Relation CSV SHA-256 does not match manifest')

    cursor.execute(f'SELECT count(*), min(retriever_version), max(retriever_version) FROM {STAGING}')
    if cursor.fetchone() != (expected, version, version):
        raise ValueError('Relation CSV row count or version does not match manifest')

    if not reused:
        cursor.execute(f'INSERT INTO rec.item_neighbors ({COLUMNS}) SELECT {COLUMNS} FROM {STAGING}')
        cursor.execute("""
            UPDATE rec.recommendation_relation_versions
            SET state = 'ready', source_sha256 = %s, expected_rows = %s, train_cutoff_time_utc = %s
            WHERE retriever_version = %s
        """, (csv_sha, expected, last_action, version))

    cursor.execute('SELECT count(*) FROM rec.item_neighbors WHERE retriever_version = %s', (version,))
    if cursor.fetchone()[0] != expected:
        raise ValueError('Stored relation row count does not match manifest')
    cursor.execute(f"""
        SELECT source_item_id FROM {STAGING} GROUP BY source_item_id ORDER BY source_item_id
    """)
    ids = [row[0] for row in cursor.fetchall()]
    count = min(len(ids), SAMPLE_LIMIT)
    sample = [ids[i * (len(ids) - 1) // max(count - 1, 1)] for i in range(count)]
    cursor.execute(f"""
        SELECT source_item_id, neighbor_item_id, similarity FROM {STAGING}
        WHERE source_item_id = ANY(%s::bigint[]) ORDER BY source_item_id, neighbor_rank
    """, (sample,))
    wanted = {item: [] for item in sample}
    for source, neighbor, similarity in cursor:
        wanted[source].append((neighbor, similarity))
    raw_json = (bundle / 'neighbors.json').read_bytes()
    if sha256(raw_json).hexdigest() != json_sha:
        raise ValueError('Relation JSON SHA-256 does not match manifest')
    source = json.loads(raw_json)
    if any(source.get(str(item)) != [list(pair) for pair in wanted[item]] for item in sample):
        raise ValueError('JSON sample batch differs from the relation CSV')
    started_lookup = perf_counter()
    actual = PostgresRelationReader(connection, version).get_many(sample)
    lookup_ms = (perf_counter() - started_lookup) * 1000
    if actual != wanted:
        raise ValueError('Sample batch lookup differs from the loaded CSV')
    return sample, wanted, lookup_ms


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True, help='Exported relation bundle with its generation report')
    args = parser.parse_args()
    dsn = os.environ.get('REC_POSTGRES_DSN')
    if not dsn:
        parser.error('Set REC_POSTGRES_DSN for the agreed PostgreSQL environment')

    from psycopg import Error, connect

    try:
        with connect(dsn, connect_timeout=10) as connection:
            report = load_relations(connection, args.bundle)
    except Error as exc:
        parser.exit(1, f'PostgreSQL import failed ({exc.sqlstate or type(exc).__name__}).\n')
    except (KeyError, ValueError, OSError) as exc:
        parser.exit(1, f'Relation bundle verification failed: {exc}\n')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
