"""Migrate the October–December common Parquet column names and verify identity."""
import argparse
import hashlib
import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq


MONTHS = ('Oct', 'Nov', 'Dec')
RENAMES = {'source': 'source_file', 'event_seq': 'source_row'}
IDENTITY_COLUMNS = ['event_id', *RENAMES]
RENAMED_IDENTITY_COLUMNS = ['event_id', *RENAMES.values()]


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def migrate(source, target):
    staging = target.with_suffix('.parquet.partial')
    if target.exists() or staging.exists():
        raise FileExistsError(target if target.exists() else staging)
    original = pq.ParquetFile(source)
    schema = original.schema_arrow
    if not all(name in schema.names for name in IDENTITY_COLUMNS) or any(
            name in schema.names for name in RENAMES.values()):
        raise ValueError(f'Unexpected input schema for {source.name}: {schema.names}')
    renamed = pa.schema([field.with_name(RENAMES.get(field.name, field.name)) for field in schema],
                        metadata=schema.metadata)
    try:
        with pq.ParquetWriter(staging, renamed, compression='snappy') as writer:
            for index in range(original.num_row_groups):
                rows = original.read_row_group(index)
                writer.write_table(pa.Table.from_arrays(rows.columns, schema=renamed), row_group_size=rows.num_rows)
        with pq.ParquetFile(staging) as result:
            if (result.metadata.num_rows != original.metadata.num_rows
                    or result.num_row_groups != original.num_row_groups
                    or not result.schema_arrow.equals(renamed, check_metadata=True)):
                raise ValueError(f'Parquet schema or row counts differ for {source.name}')
            for index in range(original.num_row_groups):
                expected = original.read_row_group(index, columns=IDENTITY_COLUMNS).select(IDENTITY_COLUMNS)
                actual = result.read_row_group(index, columns=RENAMED_IDENTITY_COLUMNS).select(RENAMED_IDENTITY_COLUMNS)
                if not expected.rename_columns(RENAMED_IDENTITY_COLUMNS).equals(actual):
                    raise ValueError(f'Event identity/order differs in {source.name}, row group {index}')
        report = {
            'file': target.name, 'previous_parquet_rows': original.metadata.num_rows,
            'parquet_rows': original.metadata.num_rows, 'row_groups_checked': original.num_row_groups,
            'event_id_order_matches': True, 'source_file_and_row_values_match': True,
            'old_parquet_sha256': sha256(source), 'parquet_sha256': sha256(staging),
            'parquet_bytes': staging.stat().st_size,
        }
        os.link(staging, target)
        return report
    finally:
        original.close()
        staging.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    args.destination.mkdir(parents=True, exist_ok=False)
    previous = json.loads((args.source / 'verification.json').read_text(encoding='utf-8-sig'))
    report = {'complete': False, 'renamed_columns': RENAMES, 'months': {}}
    for month in MONTHS:
        name = f'2019-{month}.parquet'
        values = migrate(args.source / name, args.destination / name)
        expected = previous['months'][month]
        if values['old_parquet_sha256'] != expected['parquet_sha256'] or values['parquet_rows'] != expected['parquet_rows']:
            raise ValueError(f'Input {name} does not match the previous common Parquet verification')
        values['source_sha256'] = expected['source_sha256']
        values['duplicate_event_ids'] = expected['duplicate_event_ids']
        report['months'][month] = values
        print(json.dumps(values), flush=True)
    report['total_rows'] = sum(month['parquet_rows'] for month in report['months'].values())
    report['complete'] = True
    (args.destination / 'verification.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
