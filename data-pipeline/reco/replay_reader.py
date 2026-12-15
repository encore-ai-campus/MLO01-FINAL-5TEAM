"""Bounded, single-threaded Parquet reader with exact committed-cursor resume.

The unchanged source SHA-256 is checked by DurableReplaySink before this reader
is used. Row-group statistics are an optimization only; absent/unsafe statistics
fall back to scanning. The exact cursor must be found before any new row is read
out, and a full-source resume can additionally check the skipped row count.
"""
import json
import os
from datetime import datetime, timezone

from data06 import event_schema as fields


def _cursor(value):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError('Invalid committed Parquet cursor')
    stamp, source, row = value
    if isinstance(stamp, str):
        stamp = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    if (not isinstance(stamp, datetime) or stamp.tzinfo is None
            or not isinstance(source, str) or not source
            or type(row) is not int or row < 0):
        raise ValueError('Invalid committed Parquet cursor')
    return stamp.astimezone(timezone.utc), source, row


def _group_upper_bound(metadata, indices):
    values = []
    for index in indices:
        stats = metadata.column(index).statistics
        if stats is None or not stats.has_min_max or stats.null_count != 0:
            return None
        values.append(stats.max)
    stamp, source, row = values
    if (not isinstance(stamp, datetime) or stamp.tzinfo is None
            or not isinstance(source, str) or not source
            or type(row) is not int or row < 0):
        return None
    return stamp.astimezone(timezone.utc), source, row


def events_in_order(source, *, resume_cursor=None, expected_prefix_rows=None,
                    batch_rows=None, progress=None):
    import pyarrow as pa
    import pyarrow.parquet as pq

    batch_rows = int(batch_rows if batch_rows is not None else
                     os.getenv('DATA06_REPLAY_READ_BATCH_ROWS', '2048'))
    if not 1 <= batch_rows <= 8192:
        raise ValueError('Parquet read batch must be between 1 and 8192 rows')
    cursor = None if resume_cursor is None else _cursor(resume_cursor)
    if expected_prefix_rows is not None:
        if type(expected_prefix_rows) is not int or expected_prefix_rows < 0:
            raise ValueError('Invalid committed Parquet row count')
        if cursor is None and expected_prefix_rows:
            raise ValueError('Committed rows require a cursor')
    parquet = pq.ParquetFile(source, pre_buffer=False, buffer_size=0,
                             memory_map=False)
    names = parquet.schema_arrow.names
    choose = lambda canonical, legacy: (canonical if canonical in names else legacy)
    order_names = [choose('event_time', 'event_time_utc'),
                   choose('source_file', fields.SOURCE_FILE),
                   choose('source_row', fields.SOURCE_ROW)]
    if order_names[0] not in names and 'occurred_at' in names:
        order_names[0] = 'occurred_at'
    indices = [names.index(name) for name in order_names]
    previous = None
    skipped_rows = skipped_groups = yielded_rows = scanned_rows = 0
    cursor_found = cursor is None
    prefix_checked = cursor is None

    def record(stage):
        if progress is not None:
            rss = None
            try:
                with open('/proc/self/status') as status:
                    rss = next(int(line.split()[1]) * 1024 for line in status
                               if line.startswith('VmRSS:'))
            except (OSError, StopIteration):
                pass
            progress({'stage': stage, 'skipped_row_groups': skipped_groups,
                      'skipped_rows': skipped_rows, 'scanned_rows': scanned_rows,
                      'yielded_rows': yielded_rows, 'batch_rows': batch_rows,
                      'use_threads': False, 'cursor_found': cursor_found,
                      'reader_scope': 'one_row_group',
                      'arrow_allocated_bytes': pa.total_allocated_bytes(),
                      'arrow_peak_bytes': pa.default_memory_pool().max_memory(),
                      'rss_bytes': rss})

    record('replay_reader_started')
    try:
        for group in range(parquet.num_row_groups):
            metadata = parquet.metadata.row_group(group)
            upper = _group_upper_bound(metadata, indices) if cursor is not None else None
            # Strictly before the cursor: its containing group is always read,
            # so the original position is verified rather than guessed.
            if not cursor_found and upper is not None and upper < cursor:
                skipped_rows += metadata.num_rows
                skipped_groups += 1
                continue
            for batch in parquet.iter_batches(row_groups=[group],
                                               batch_size=batch_rows,
                                               use_threads=False):
                for event in batch.to_pylist():
                    scanned_rows += 1
                    if 'source_file' in event:
                        event[fields.SOURCE_FILE] = event['source_file']
                    if 'source_row' in event:
                        event[fields.SOURCE_ROW] = event['source_row']
                    if fields.EVENT_TIME not in event:
                        event[fields.EVENT_TIME] = event.get('occurred_at', event.get('event_time_utc'))
                    stamp = event[fields.EVENT_TIME]
                    row = event[fields.SOURCE_ROW]
                    name = event[fields.SOURCE_FILE]
                    if stamp is None or row is None or not name:
                        raise ValueError(f'Missing replay order fields at {event[fields.EVENT_ID]}')
                    key = stamp, name, row
                    if previous is not None and key <= previous:
                        raise ValueError(f'Events are out of order or repeated at {event[fields.EVENT_ID]}')
                    previous = key
                    if cursor is not None and key <= cursor:
                        skipped_rows += 1
                        if key == cursor:
                            cursor_found = True
                        continue
                    if not cursor_found:
                        raise ValueError('Committed Parquet cursor was not found in the source')
                    if not prefix_checked:
                        if expected_prefix_rows is not None and skipped_rows != expected_prefix_rows:
                            raise ValueError('Committed Parquet count and cursor disagree')
                        prefix_checked = True
                        record('replay_reader_resumed')
                    yielded_rows += 1
                    yield event
            if progress is not None and group % 64 == 0:
                record('replay_reader_progress')
        if not cursor_found:
            raise ValueError('Committed Parquet cursor was not found in the source')
        if expected_prefix_rows is not None and skipped_rows != expected_prefix_rows:
            raise ValueError('Committed Parquet count and cursor disagree')
        record('replay_reader_finished')
    finally:
        parquet.close()
