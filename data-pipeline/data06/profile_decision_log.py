"""Break down decision latency from the benchmark's saved Spark logs."""
import argparse
import json
import math
import re
from collections import defaultdict
from pathlib import Path


INLINE_GC = re.compile(r'(?<=\S)\[\d+(?:\.\d+)?s\]\[\w+\]\[gc[^\]]*\] GC\(\d+\)[^\r\n]*\r?\n')


def summarize(points, unit='ms'):
    if not points:
        return None
    values = sorted(points)
    return {'n': len(values), **{f'p{p}_{unit}': values[math.ceil(p * len(values) / 100) - 1]
                                 for p in (50, 95, 99)}}


def profile_shuffle_and_state(event_log, timing, states):
    missing = timing.keys() - states.keys()
    if missing:
        raise ValueError(f'Missing state progress for batches: {sorted(missing)}')
    shuffle = defaultdict(list)
    with event_log.open(encoding='utf-8') as stream:
        for line in stream:
            row = json.loads(line)
            if row['Event'] != 'SparkListenerTaskEnd' or row['Task End Reason']['Reason'] != 'Success':
                continue
            launch = row['Task Info']['Launch Time']
            batch = next((batch for batch, times in timing.items()
                          if times['collect_started_ms'] <= launch <= times['collected_ms']), None)
            if batch is not None:
                shuffle[batch].append(row['Task Metrics'])
    if shuffle.keys() != timing.keys():
        raise ValueError('Missing Spark tasks for measured decision batches')

    batch_points = defaultdict(list)
    for batch, tasks in shuffle.items():
        writes = [task.get('Shuffle Write Metrics', {}) for task in tasks]
        reads = [task.get('Shuffle Read Metrics', {}) for task in tasks]
        write_ms = sum(row.get('Shuffle Write Time', 0) for row in writes) / 1_000_000
        fetch_ms = sum(row.get('Fetch Wait Time', 0) for row in reads)
        operators = states[batch]['operators']
        if not operators:
            raise ValueError(f'Missing state operators for batch {batch}')
        custom = [row['customMetrics'] for row in operators]
        metrics = {
            'shuffle_bytes_written': sum(row.get('Shuffle Bytes Written', 0) for row in writes),
            'shuffle_records_written': sum(row.get('Shuffle Records Written', 0) for row in writes),
            'shuffle_remote_bytes_read': sum(row.get('Remote Bytes Read', 0) for row in reads),
            'shuffle_write_ms': write_ms,
            'shuffle_fetch_wait_ms': fetch_ms,
            'shuffle_write_and_fetch_wait_ms': write_ms + fetch_ms,
            'state_operator_update_ms': sum(row['allUpdatesTimeMs'] for row in operators),
            'state_operator_commit_ms': sum(row['commitTimeMs'] for row in operators),
        }
        for name in ('rocksdbGetLatency', 'rocksdbPutLatency', 'rocksdbCommitFileSyncLatencyMs',
                     'rocksdbGetCount', 'rocksdbPutCount'):
            if all(name in row for row in custom):
                metrics[name] = sum(row[name] for row in custom)
        for name, value in metrics.items():
            batch_points[name].append(value)
    return {'batches': len(shuffle), 'tasks': sum(map(len, shuffle.values())),
            'totals': {name: sum(values) for name, values in batch_points.items()},
            'batch_percentiles': {name: summarize(values, 'bytes' if 'bytes' in name else
                                                  'count' if name.endswith('Count') else
                                                  'records' if name == 'shuffle_records_written' else 'ms')
                                  for name, values in batch_points.items()}}


def profile(path, warmup, expected_events, trigger_ms, event_log=None):
    log = INLINE_GC.sub('', path.read_text(encoding='utf-8', errors='replace'))
    progress = {}
    timing = {}
    states = {}
    markers = {'DATA07_SPLIT ': progress, 'DATA06_KEYED_TIMING ': timing, 'DATA07_STATE ': states}
    for line in log.splitlines():
        for marker, target in markers.items():
            if line.startswith(marker):
                record = json.loads(line[len(marker):])
                if record['batch'] in target:
                    raise ValueError(f'Duplicate {marker.strip()} batch {record["batch"]}')
                target[record['batch']] = record

    rows = sorted((arrival, batch, classified, classify_us)
                  for batch, times in timing.items() for arrival, classified, classify_us in times['rows'])
    if len(rows) != warmup + expected_events:
        raise ValueError(f'Expected {warmup + expected_events} total rows, got {len(rows)}')
    if warmup and rows[warmup - 1][0] == rows[warmup][0]:
        raise ValueError('The warmup and measured inputs share a broker timestamp')

    event_metrics = defaultdict(list)
    event_batches = {row[1] for row in rows[warmup:]}
    batch_metrics = defaultdict(list)
    for batch in event_batches:
        record = timing[batch]
        last_classified = max(classified for _, classified, _ in record['rows'])
        batch_metrics['last_executor_classified_to_collected'].append(record['collected_ms'] - last_classified)
    overruns = 0
    for batch in sorted(event_batches & progress.keys()):
        record = progress[batch]
        duration = record['trigger_ms']
        overruns += duration > trigger_ms
        for metric in ('triggerExecution', 'latestOffset', 'getBatch', 'queryPlanning',
                       'walCommit', 'addBatch', 'commitOffsets'):
            if metric in record['durations_ms']:
                batch_metrics[metric].append(record['durations_ms'][metric])
        if {'walCommit', 'commitOffsets'} <= record['durations_ms'].keys():
            batch_metrics['offset_and_commit_logs'].append(record['durations_ms']['walCommit']
                                                           + record['durations_ms']['commitOffsets'])

    for arrival, batch, classified, classify_us in rows[warmup:]:
        record = timing[batch]
        event_metrics['kafka_to_executor_classified'].append(classified - arrival)
        event_metrics['single_row_classify'].append(classify_us / 1000)
        event_metrics['executor_classified_to_collected'].append(record['collected_ms'] - classified)
        event_metrics['collected_to_publish'].append(record['publish_started_ms'] - record['collected_ms'])
        event_metrics['publish_to_ack'].append(record['acked_ms'] - record['publish_started_ms'])
        if batch in progress:
            batch_start = progress[batch]['committed_ms'] - progress[batch]['trigger_ms']
            event_metrics['kafka_to_batch_start'].append(batch_start - arrival)
            event_metrics['batch_start_to_executor_classified'].append(classified - batch_start)
            event_metrics['batch_start_to_collect'].append(record['collect_started_ms'] - batch_start)
            event_metrics['collect_start_to_executor_classified'].append(classified - record['collect_started_ms'])

    result = {'events': expected_events, 'warmup': warmup, 'trigger_ms': trigger_ms,
            'event_batches': len(event_batches), 'event_batches_with_progress': len(event_batches & progress.keys()),
            'trigger_overruns': overruns,
            'incomplete_batch_timing_events': expected_events - len(event_metrics['kafka_to_batch_start']),
            'event_metrics': {name: summarize(values) for name, values in event_metrics.items()},
            'batch_metrics': {name: summarize(values) for name, values in batch_metrics.items()}}
    if event_log is not None:
        result['shuffle_and_state'] = profile_shuffle_and_state(
            event_log, {batch: timing[batch] for batch in event_batches}, states)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    parser.add_argument('--events', type=int, required=True)
    parser.add_argument('--warmup', type=int, default=20)
    parser.add_argument('--trigger-ms', type=int, default=500)
    parser.add_argument('--spark-events', type=Path)
    args = parser.parse_args()
    print(json.dumps(profile(args.log, args.warmup, args.events, args.trigger_ms, args.spark_events), indent=2))
