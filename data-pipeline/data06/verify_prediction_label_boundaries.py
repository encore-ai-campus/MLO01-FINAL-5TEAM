"""Recheck stored prediction logs and exercise #201 cutoff and late-event cases."""
import argparse
import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

import pyarrow.parquet as pq

from reco.prediction_labels import build_labels, read_visits, write_labels
from reco.store import checksum


def verify(database, visits_folder, inspect_log, output):
    output.mkdir(parents=True, exist_ok=False)
    marker = 'FEEDBACK_ROW '
    with inspect_log.open(encoding='utf-8') as stream:
        logs = [json.loads(line[len(marker):]) for line in stream if line.startswith(marker)]
    visits, _ = read_visits(visits_folder)
    baseline = build_labels(logs, visits, database)
    expected_baseline = {
        'future_purchase': (1, 'final', None), 'earlier_purchase_only': (0, 'final', None),
        'no_purchase': (0, 'final', None), 'open_visit': (None, 'pending', 'visit_open'),
        'human_demo': (None, 'excluded', 'human_demo'), 'load_test': (None, 'excluded', 'load_test'),
        'same_second': (None, 'excluded', 'purchase_at_prediction_time'),
        'missing_visit': (None, 'pending', 'visit_not_found'),
    }

    def status(row):
        return row['label'], row['status'], row['reason']

    assert {row['prediction_id']: status(row) for row in baseline} == expected_baseline
    positive = next(row for row in logs if row['prediction_id'] == 'future_purchase')
    negative = next(row for row in logs if row['prediction_id'] == 'no_purchase')
    target = negative['session_id']
    visit = visits[target]

    def named(log, name, run_id='card201-local'):
        return {**log, 'prediction_id': name, 'request_id': f'request-{name}', 'replay_run_id': run_id}

    additions = []
    for name, delta in (('cutoff_before', -1), ('cutoff_equal', 0), ('cutoff_after', 1)):
        snapshot = {target: {**visit, 'complete_before_utc': visit['closed_at'] + timedelta(seconds=delta)}}
        row, = build_labels([named(negative, name)], snapshot, database)
        assert status(row) == ((0, 'final', None) if delta > 0 else
                               (None, 'pending', 'completion_boundary_not_past_close'))
        additions.append(row)
    late_inputs = [
        {'status': 'late', 'source': 'replay', 'replay_run_id': 'card201-late',
         'user_id': positive['user_id'], 'session_id': positive['session_id']},
        {'judge_result': 'late', 'source': 'replay', 'replay_run_id': 'card201-late',
         'user_id': negative['user_id'], 'session_id': None, 'event_time_utc': negative['replay_time']},
    ]
    late = build_labels([named(positive, 'late_purchase_visit', 'card201-late'),
                         named(negative, 'late_nonpurchase_visit', 'card201-late'),
                         named(negative, 'unaffected_other_run')], visits, database, late_records=late_inputs)
    assert [status(row) for row in late] == [(None, 'excluded', 'late_event_in_visit')] * 2 + [(0, 'final', None)]
    additions.extend(late)
    rows = baseline + additions
    output_path = output / 'prediction_labels.parquet'
    write_labels(rows, output_path)
    restored = pq.read_table(output_path).to_pylist()
    assert len({(row['replay_run_id'], row['prediction_id']) for row in restored}) == len(rows)
    report = {'base_delta_prediction_rows': len(baseline), 'additional_cases': len(additions),
              'checked_predictions': len(rows), 'status_counts': dict(Counter(row['status'] for row in restored)),
              'late_sessions_excluded': sum(row['reason'] == 'late_event_in_visit' for row in restored),
              'parquet_sha256': checksum(output_path), 'cases': restored}
    (output / 'verification.json').write_text(json.dumps(report, default=str, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: value for key, value in report.items() if key != 'cases'}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('database', 'visits', 'inspect-log', 'output'):
        parser.add_argument(f'--{name}', type=Path, required=True)
    args = parser.parse_args()
    verify(args.database, args.visits, args.inspect_log, args.output)
