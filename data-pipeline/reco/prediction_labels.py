"""Join local prediction logs to mature visits and timestamped purchases."""
import json
import sqlite3
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from .core import Event
from .store import checksum


def read_visits(folder):
    manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    path = folder / 'visit_outcomes.parquet'
    expected = manifest['files'][path.name]
    if checksum(path) != expected['sha256']:
        raise ValueError('Visit Parquet checksum differs')
    table = pq.read_table(path)
    visits = {row['visit_id']: row for row in table.to_pylist()}
    if not table.num_rows == len(visits) == expected['rows']:
        raise ValueError('Visit rows or keys differ from manifest')
    return visits, manifest


def visit_events(connection, visit):
    rows = [Event(*row) for row in connection.execute(
        'SELECT * FROM events WHERE user_id=? AND ts BETWEEN ? AND ? ORDER BY ts,source,row_no',
        (visit['user_id'], int(visit['started_at'].timestamp()), int(visit['last_event_at'].timestamp())))]
    start_id = visit['visit_id'].split(':', 1)[1]
    if not rows or rows[0].event_id != start_id or len(rows) != visit['event_count']:
        raise ValueError(f"Event history differs from visit {visit['visit_id']}")
    if visit['is_closed']:
        known = sorted({row.item for row in rows if row.action == 2})
        if known != visit['purchased_product_ids'] or bool(known) != visit['purchased']:
            raise ValueError(f"Purchase history differs from visit {visit['visit_id']}")
    return rows


def replay_timestamp(value):
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00')) if isinstance(value, str) else value
    # Spark's local Delta inspect uses an explicitly UTC SQL session.
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def normalize_prediction(log):
    """Read team Delta columns; retain legacy names only when the new key is absent.

    request_id is nullable and is never the identity of a prediction. V2 wire
    fields must first go through delta_contract.feedback_record at ingestion.
    """
    result = dict(log)
    for current, legacy in (('replay_time_utc', 'replay_time'),
                            ('conversion_model_version', 'model_version'),
                            ('purchase_probability', 'prediction_probability')):
        if current not in result and legacy in result:
            result[current] = result[legacy]
    if result.get('replay_time_utc') is None:
        raise ValueError('PREDICTION_TIME_REQUIRED')
    return result


def marked_late_visits(visits, records):
    """Resolve late records with no session ID from the replay user's session interval."""
    flagged = set()
    if not records:
        return flagged
    by_user = defaultdict(list)
    for visit_id, visit in visits.items():
        by_user[str(visit['user_id'])].append((visit['started_at'], visit_id))
    for intervals in by_user.values():
        intervals.sort()
    for record in records:
        source = record.get('source', 'replay')
        is_replay = source == 'replay' or (isinstance(source, str) and source.endswith('.csv.gz'))
        if record.get('status', record.get('judge_result')) != 'late' or not is_replay:
            continue
        run_id = record.get('replay_run_id') or record.get('run_id')
        if not run_id:
            raise ValueError('Late replay events require a replay run ID')
        user_id = str(record['user_id'])
        visit_id = record.get('session_id')
        if visit_id in visits and str(visits[visit_id]['user_id']) == user_id:
            flagged.add((run_id, visit_id))
            continue
        intervals = by_user.get(user_id, ())
        raw_time = record.get('event_time_utc') or record.get('event_time')
        at = replay_timestamp(raw_time) if isinstance(raw_time, str) else raw_time
        if at is None:
            raise ValueError('Late replay events without a session ID require an event time')
        index = bisect_right(intervals, at, key=lambda pair: pair[0]) - 1
        if index >= 0:
            _, candidate = intervals[index]
            if at <= visits[candidate]['last_event_at'] + timedelta(minutes=30):
                flagged.add((run_id, candidate))
    return flagged


def classify(log, predicted, visit, events, *, has_late_events=False):
    if log['source'] != 'replay':
        return None, 'excluded', log['source'], None
    if visit is None:
        return None, 'pending', 'visit_not_found', None
    if log['user_id'] != str(visit['user_id']):
        return None, 'excluded', 'user_mismatch', None
    if not visit['started_at'] <= predicted <= visit['watermark']:
        return None, 'excluded', 'outside_observed_visit', None
    if has_late_events or visit.get('has_late_events', False):
        return None, 'excluded', 'late_event_in_visit', None
    if not visit['is_closed']:
        return None, 'pending', 'visit_open', None
    if predicted >= visit['closed_at']:
        return None, 'excluded', 'outside_observed_visit', None
    purchased = [datetime.fromtimestamp(row.ts, timezone.utc) for row in events if row.action == 2]
    if predicted in purchased:
        return None, 'excluded', 'purchase_at_prediction_time', None
    future = next((at for at in purchased if at > predicted), None)
    complete_before = visit.get('complete_before_utc', visit['watermark'])
    if future is None and (complete_before is None or complete_before <= visit['closed_at']):
        return None, 'pending', 'completion_boundary_not_past_close', None
    return int(future is not None), 'final', None, future


def build_labels(logs, visits, database, *, late_records=()):
    result = []
    keys = set()
    histories = {}
    late_visits = marked_late_visits(visits, late_records)
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as connection:
        for log in logs:
            if log['log_type'] != 'prediction':
                continue
            log = normalize_prediction(log)
            key = (log['replay_run_id'], log['prediction_id'])
            if not all(key) or key in keys:
                raise ValueError(f'Missing or duplicate prediction key: {key}')
            keys.add(key)
            visit_id = log['session_id']
            visit = visits.get(visit_id)
            predicted = replay_timestamp(log['replay_time_utc'])
            eligible = (log['source'] == 'replay' and visit and visit['is_closed']
                        and log['user_id'] == str(visit['user_id'])
                        and visit['started_at'] <= predicted < visit['closed_at'])
            has_late_events = ((key[0], visit_id) in late_visits
                               or (visit is not None and visit.get('has_late_events', False)))
            if eligible and not has_late_events and visit_id not in histories:
                histories[visit_id] = visit_events(connection, visit)
            label, state, reason, purchase = classify(log, predicted, visit, histories.get(visit_id, ()),
                                                      has_late_events=has_late_events)
            result.append({
                'replay_run_id': key[0], 'prediction_id': key[1], 'request_id': log.get('request_id'),
                'visit_id': visit_id, 'user_id': log['user_id'], 'source': log['source'],
                'predicted_at': predicted, 'model_version': log.get('conversion_model_version'),
                'prediction_probability': log.get('purchase_probability'),
                'label': label, 'status': state, 'reason': reason,
                'visit_closed_at': visit['closed_at'] if state == 'final' else None,
                'first_purchase_after_prediction_at': purchase,
            })
    return result


def write_labels(rows, output: Path):
    utc = pa.timestamp('us', tz='UTC')
    schema = pa.schema([
        *((field, pa.string()) for field in ('replay_run_id', 'prediction_id', 'request_id', 'visit_id', 'user_id', 'source')),
        ('predicted_at', utc), ('model_version', pa.string()), ('prediction_probability', pa.float64()),
        ('label', pa.int8()), ('status', pa.string()), ('reason', pa.string()),
        ('visit_closed_at', utc), ('first_purchase_after_prediction_at', utc),
    ])
    table = pa.Table.from_pylist(rows, schema=schema)
    pq.write_table(table, output)
    if pq.read_table(output).to_pylist() != table.to_pylist():
        raise RuntimeError('Prediction label Parquet readback differs')
