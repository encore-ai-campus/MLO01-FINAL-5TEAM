"""Build replay visit results with the same visit policy as the October export."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

from pyspark import StorageLevel
from pyspark.sql import functions as F
from completion_guard import completion_document, publish_completion, utc
from reco.visit_outcomes import ordered_visits, visit_result
from stream import spark_session


def spark_utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def coverage(frame):
    return [row.asDict() for row in frame.groupBy(F.col('behavior_partition').alias('partition')).agg(
        F.count('*').alias('rows'), F.countDistinct('behavior_offset').alias('distinct_offsets'),
        F.min('behavior_offset').alias('minimum'), F.max('behavior_offset').alias('maximum')).collect()]


def outcomes_for_user(group, run_id, before):
    _, records = group
    events, passed, late = [], {}, []
    for kind, record in records:
        if kind == 'late':
            late.append(record)
            continue
        item = SimpleNamespace(event_id=record['event_id'], user_id=str(record['user_id']),
            time=spark_utc(record['at']), event_type=record['event_type'],
            sequence=record['sequence'])
        events.append(item)
        if kind == 'passed':
            if item.event_id in passed:
                raise ValueError('DUPLICATE_PASSED_EVENT')
            passed[item.event_id] = record['session_id']
    events.sort(key=lambda e: (e.time, e.event_id.rsplit(':', 1)[0], e.sequence))
    for visit in ordered_visits(events, datetime.min.replace(tzinfo=timezone.utc), before):
        members = [e.event_id for e in visit.events if e.event_id in passed]
        if not members:
            continue
        if any(passed[event_id] != visit.visit_id for event_id in members):
            raise ValueError('RUNTIME_AND_COMMON_VISIT_BOUNDARIES_DIFFER')
        flagged = any(row.get('session_id') == visit.visit_id or (
            not row.get('session_id') and visit.start <= spark_utc(row['at']) <= visit.deadline) for row in late)
        result = visit_result(visit, run_id, before)
        result['has_late'] = flagged
        result['replay_event_count'] = len(members)
        result['label_status'] = ('excluded_late' if flagged else
                                  'confirmed' if result['confirmed_at_utc'] else 'open_at_end')
        if flagged:
            for field in ('purchased', 'confirmed_at_utc', 'ended_at_utc', 'first_purchase_at_utc'):
                result[field] = None
        purchases = [{'replay_run_id': run_id, 'session_id': visit.visit_id, 'user_id': str(e.user_id),
                      'event_id': e.event_id, 'purchase_at_utc': e.time}
                     for e in visit.events if e.event_type == 'purchase']
        yield {'session': result, 'purchases': purchases}


SESSION_SCHEMA = ('source string,replay_run_id string,session_id string,user_id string,'
    'started_at_utc timestamp,last_event_at_utc timestamp,ended_at_utc timestamp,first_purchase_at_utc timestamp,'
    'confirmed_at_utc timestamp,complete_before_utc timestamp,event_count long,purchased boolean,'
    'has_late boolean,replay_event_count long,label_status string')
PURCHASE_SCHEMA = 'replay_run_id string,session_id string,user_id string,event_id string,purchase_at_utc timestamp'


def build(spark, args):
    completed = completion_document(args.completion)
    run_id, before, start = completed['replay_run_id'], utc(completed['complete_before_utc']), utc(args.start)
    if start >= before:
        raise ValueError('INVALID_REPLAY_INTERVAL')
    frames = {}
    # Old pinned completion documents remain reproducible; new runs use bronze.
    raw_name = 'bronze_behavior' if 'bronze_behavior' in completed['delta_versions'] else 'behavior_raw'
    for name in (raw_name, 'silver_behavior'):
        frames[name] = (spark.read.format('delta').option('versionAsOf', completed['delta_versions'][name])
                        .load(args.raw_delta if name == raw_name else args.clean_delta)
                        .where((F.col('source') == 'replay') & (F.col('replay_run_id') == run_id)))
    raw_coverage, clean_coverage = coverage(frames[raw_name]), coverage(frames['silver_behavior'])
    from completion_guard import require_coverage
    require_coverage(completed['source_end_offsets'], raw_coverage)
    require_coverage(completed['source_end_offsets'], clean_coverage)
    clean = frames['silver_behavior']
    passed = clean.where("judge_result = 'passed'")
    if passed.where('event_id IS NULL OR session_id IS NULL OR event_time_utc IS NULL').take(1):
        raise ValueError('INVALID_PASSED_EVENT')
    passed_count = passed.count()
    if passed.select('event_id').distinct().count() != passed_count:
        raise ValueError('CROSS_KEY_DUPLICATE_PASSED_EVENT')
    if passed.where((F.col('event_time_utc') < F.lit(start)) | (F.col('event_time_utc') >= F.lit(before))).take(1):
        raise ValueError('PASSED_EVENT_OUTSIDE_REPLAY_INTERVAL')
    seed = (spark.read.format('delta').option('versionAsOf', args.seed_version).load(args.seed_delta)
            .where(F.col('event_time') < F.lit(start)))
    seed_rows = seed.select('event_id', F.col('user_id').cast('string').alias('user_id'),
        F.col('event_time').alias('at'), 'event_type', F.col('event_seq').alias('sequence'))
    def keyed(frame, kind):
        return frame.rdd.map(lambda row: (str(row.user_id), (kind, row.asDict())))
    passed_rows = passed.select('event_id', 'user_id', F.col('event_time_utc').alias('at'),
                               'event_type', F.col('source_row').alias('sequence'), 'session_id')
    late_rows = clean.where("judge_result = 'late'").select('user_id', 'session_id', F.col('event_time_utc').alias('at'))
    tagged = keyed(seed_rows, 'seed').union(keyed(passed_rows, 'passed')).union(keyed(late_rows, 'late'))
    result = tagged.groupByKey(args.partitions).flatMap(lambda group: outcomes_for_user(group, run_id, before))
    schema = 'session struct<' + SESSION_SCHEMA.replace(' string', ':string').replace(' timestamp', ':timestamp').replace(' long', ':long').replace(' boolean', ':boolean') + '>,purchases array<struct<' + PURCHASE_SCHEMA.replace(' string', ':string').replace(' timestamp', ':timestamp') + '>>'
    data = spark.createDataFrame(result, schema).persist(StorageLevel.MEMORY_AND_DISK)
    output = Path(args.output)
    try:
        sessions = data.select('session.*')
        if sessions.agg(F.sum('replay_event_count')).first()[0] != passed_count:
            raise ValueError('REPLAY_EVENTS_NOT_FULLY_COVERED')
        if sessions.select('session_id').distinct().count() != sessions.count():
            raise ValueError('DUPLICATE_SESSION_RESULT')
        baseline_report = None
        if args.baseline:
            previous = spark.read.parquet(args.baseline)
            columns = ['session_id', 'user_id', 'started_at_utc', 'last_event_at_utc', 'ended_at_utc',
                       'confirmed_at_utc', 'purchased', 'event_count', 'has_late', 'label_status']
            differences = sessions.select(*columns).exceptAll(previous.select(*columns)).count()
            differences += previous.select(*columns).exceptAll(sessions.select(*columns)).count()
            if differences:
                raise ValueError('COMMON_POLICY_REGRESSION')
            old_open = previous.where("label_status = 'open_at_end' AND first_purchase_at_utc IS NOT NULL").count()
            baseline_report = {'unexpected_row_differences': differences, 'open_purchase_metadata_masked': old_open,
                               'purchase_targets_changed': False, 'original_results_overwritten': False}
        output.mkdir(parents=True, exist_ok=False)
        sessions.coalesce(1).write.parquet(str(output / 'sessions'))
        (data.select(F.explode('purchases').alias('purchase')).select('purchase.*')
             .coalesce(1).write.parquet(str(output / 'purchases')))
        published = publish_completion(output / 'processing-complete.json', completed, raw_coverage, clean_coverage)
        report = {'replay_run_id': run_id, 'source_delta_versions': completed['delta_versions'],
            'seed_delta_version': args.seed_version, 'replay_start_utc': start.isoformat(),
            'complete_before_utc': before.isoformat(), 'sessions_rows': sessions.count(), 'passed_events': passed_count,
            'session_counts': [r.asDict() for r in sessions.groupBy('label_status', 'purchased').count().collect()],
            'sessions_path': str(output / 'sessions'), 'purchases_path': str(output / 'purchases'),
            'coverage_checked': published['coverage_checked'], 'common_policy': 'reco.visit_outcomes / ML Visit',
            'baseline_comparison': baseline_report, 'fixture_only': False}
        (output / 'manifest.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        return report
    finally:
        data.unpersist()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('completion', 'start', 'raw-delta', 'clean-delta', 'seed-delta', 'output'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--seed-version', type=int, required=True)
    parser.add_argument('--baseline')
    parser.add_argument('--partitions', type=int, default=2)
    args = parser.parse_args()
    if args.seed_version < 0 or args.partitions < 1:
        parser.error('Use nonnegative Delta versions and positive partitions')
    spark = spark_session('data-session-outcomes')
    try:
        print(json.dumps(build(spark, args), ensure_ascii=False), flush=True)
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
