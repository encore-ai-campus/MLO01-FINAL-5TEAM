"""Prepare the purchase snapshot's truth.jsonl from one run of team replay labels."""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

from ml.conversion_model.storage import digest, staging_directory


VISIT_CLOSE_BASES = ('deadline', 'first_closed_second')


def utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('Expected a timezone-aware timestamp')
    return value.astimezone(timezone.utc)


def identity(row):
    session = row.get('session_id', row.get('visit_id'))
    if 'visit_id' in row and session != row['visit_id']:
        raise ValueError('session_id and visit_id disagree')
    ids = (row['prediction_id'], session, row['user_id'])
    if any(not isinstance(value, str) or not value.strip() for value in ids):
        raise ValueError('Expected string prediction, session and user IDs')
    return ids


def read_confirmations(path, run_id, *, expected_snapshot_id=None):
    confirmations = {}
    if path is None:
        return confirmations
    with path.open(encoding='utf-8-sig') as stream:
        for line in stream:
            row = json.loads(line)
            if (row['source'], row['replay_run_id']) != ('replay', run_id):
                continue
            if ((expected_snapshot_id is not None or 'fixture_only' in row)
                    and row.get('fixture_only') is not False):
                raise ValueError('Confirmation fixture_only must be false for actual training truth')
            if expected_snapshot_id is not None and row.get('snapshot_id') != expected_snapshot_id:
                raise ValueError('Confirmation snapshot_id differs from the requested snapshot')
            prediction, session, user = identity(row)
            if prediction in confirmations:
                raise ValueError('Duplicate confirmation for the same prediction')
            confirmations[prediction] = (session, user, utc(row['confirmed_at_utc']))
    return confirmations


def import_truth(labels, run_id, output, confirmations=None, *, visits=None, visit_close_basis='deadline',
                 expected_snapshot_id=None):
    import pyarrow.parquet as pq

    if not run_id.strip():
        raise ValueError('A replay run identifier is required')
    if visit_close_basis not in VISIT_CLOSE_BASES:
        raise ValueError('Unknown visit close basis')
    if expected_snapshot_id is not None and (not isinstance(expected_snapshot_id, str)
                                            or not expected_snapshot_id.strip()):
        raise ValueError('Expected a nonempty snapshot ID')
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    inputs = {path: digest(path) for path in (labels, confirmations) if path is not None}
    extra = read_confirmations(confirmations, run_id, expected_snapshot_id=expected_snapshot_id)
    seen, statuses = set(), Counter()
    checked_closes = 0
    with staging_directory(output.parent) as stage, pq.ParquetFile(labels) as parquet:
        fields = set(parquet.schema_arrow.names)
        columns = {'prediction_id', 'source', 'replay_run_id', 'user_id', 'status', 'label', 'reason', 'visit_closed_at'}
        if not columns <= fields or not fields.intersection({'session_id', 'visit_id'}):
            raise ValueError('Missing team prediction label columns')
        if expected_snapshot_id is not None and not {'snapshot_id', 'fixture_only'} <= fields:
            raise ValueError('Team training labels require snapshot_id and fixture_only columns')
        columns.update(fields.intersection({'session_id', 'visit_id', 'confirmed_at_utc', 'snapshot_id', 'fixture_only'}))
        temporary = stage / 'truth.jsonl'
        with temporary.open('w', encoding='utf-8', newline='\n') as stream:
            for batch in parquet.iter_batches(columns=sorted(columns)):
                for row in batch.to_pylist():
                    if (row['source'], row['replay_run_id']) != ('replay', run_id):
                        continue
                    if 'fixture_only' in row and row['fixture_only'] is not False:
                        raise ValueError('Test-only or unknown fixture_only labels cannot be training truth')
                    if expected_snapshot_id is not None and row['snapshot_id'] != expected_snapshot_id:
                        raise ValueError('Prediction label snapshot_id differs from the requested snapshot')
                    prediction, session, user = identity(row)
                    if prediction in seen:
                        raise ValueError(f'Duplicate prediction in replay run: {prediction}')
                    seen.add(prediction)
                    confirmation = extra.pop(prediction, None)
                    available = row.get('confirmed_at_utc')
                    available = utc(available) if available is not None else None
                    if confirmation:
                        if (session, user) != confirmation[:2] or (available is not None and available != confirmation[2]):
                            raise ValueError(f'Conflicting confirmation for {prediction}')
                        available = confirmation[2]
                    status, label, reason = row['status'], row['label'], row['reason']
                    record = dict(source='replay', replay_run_id=run_id, prediction_id=prediction,
                                  session_id=session, user_id=user)
                    if status == 'final':
                        if type(label) is not int or label not in (0, 1) or reason:
                            raise ValueError(f'Invalid final label for {prediction}')
                        closed = utc(row['visit_closed_at'])
                        deadline = closed
                        if visit_close_basis == 'first_closed_second':
                            if closed.microsecond:
                                raise ValueError(f'Expected a whole-second visit close for {prediction}')
                            deadline -= timedelta(seconds=1)
                        if visits is not None:
                            visit = visits.get(('replay', run_id, session)) or visits.get(session)
                            if (not visit or (visit.get('source'), visit.get('replay_run_id'), visit.get('user_id'))
                                    != ('replay', run_id, user) or not visit.get('ended_at_utc')
                                    or utc(visit['ended_at_utc']) != deadline):
                                raise ValueError(f'Team visit close differs from the frozen visit for {prediction}')
                            checked_closes += 1
                        if available is None:
                            status, label, reason = 'pending', None, 'awaiting_truth'
                        elif available <= deadline or (visit_close_basis == 'first_closed_second' and available < closed):
                            raise ValueError(f'Confirmation must follow session close for {prediction}')
                        else:
                            status = 'confirmed'
                            record['confirmed_at_utc'] = available.isoformat()
                    elif (status not in ('pending', 'excluded') or available is not None or label is not None
                          or (status == 'excluded' and not reason)):
                        raise ValueError(f'Invalid label state for {prediction}')
                    record.update(status=status, label=label)
                    if reason:
                        record['reason'] = reason
                    stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
                    statuses[status] += 1
        if not seen or extra:
            raise ValueError('No replay labels or unmatched confirmations for this run')
        if any(digest(path) != expected for path, expected in inputs.items()):
            raise ValueError('Input changed while importing labels')
        output_hash = digest(temporary)
        os.link(temporary, output)
    receipt = {'replay_run_id': run_id, 'states': dict(statuses), 'labels_sha256': inputs[labels],
               'confirmations_sha256': inputs.get(confirmations), 'truth_sha256': output_hash,
               'visit_close_basis': visit_close_basis}
    if visits is not None:
        receipt['verified_final_visit_closes'] = checked_closes
    if expected_snapshot_id is not None:
        receipt.update(snapshot_id=expected_snapshot_id, fixture_only=False)
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--labels', required=True, type=Path)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--confirmations', type=Path)
    parser.add_argument('--snapshot-id', help='Require actual, non-test labels from this snapshot')
    parser.add_argument('--visit-close-basis', choices=VISIT_CLOSE_BASES, default='deadline')
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(import_truth(args.labels, args.run_id, args.out, args.confirmations,
                                  visit_close_basis=args.visit_close_basis,
                                  expected_snapshot_id=args.snapshot_id), ensure_ascii=False))
