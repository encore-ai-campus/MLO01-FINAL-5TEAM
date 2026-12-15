"""Pin Delta snapshots after Kafka, Spark decisions and the Redis sink cover a cutoff."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import os
import time

from confluent_kafka import Consumer, TopicPartition
from delta.tables import DeltaTable
from pyspark.sql import Window, functions as F

from boundary_coverage import MODE
from run import pin
from verify_tools import spark_session


def positions(frame, bounds):
    """Reduce physical Kafka offsets to ranges without collecting individual events."""
    unique = frame.groupBy('partition', 'offset').count()
    groups = unique.withColumn('island', F.col('offset') - F.row_number().over(
        Window.partitionBy('partition').orderBy('offset')))
    rows = {key: dict(partition=int(key), rows=0, distinct_offsets=0, offset_ranges=[]) for key in bounds}
    spans = groups.groupBy('partition', 'island').agg(
        F.min('offset').alias('low'), (F.max('offset') + 1).alias('high'),
        F.sum('count').alias('rows'), F.count('*').alias('distinct'))
    for span in spans.orderBy('partition', 'low').collect():
        target = rows[str(span.partition)]
        target['offset_ranges'].append([span.low, span.high])
        target['rows'] += span.rows
        target['distinct_offsets'] += span.distinct
    return list(rows.values())


def snapshot(spark, path):
    if not DeltaTable.isDeltaTable(spark, path):
        return None, None
    version = int(DeltaTable.forPath(spark, path).history(1).first().version)
    return version, spark.read.format('delta').option('versionAsOf', version).load(path)


def within(frame, bounds):
    rule = F.lit(False)
    for key, (start, end) in bounds.items():
        rule |= (F.col('partition') == int(key)) & (F.col('offset') >= start) & (F.col('offset') < end)
    return frame.where(rule)


def prove(spark, cutoff, bounds, source, raw_path, clean_path, consumer, refined, source_coverage=None):
    from coverage_compare import cached_clean, exact_rows_match
    entered = time.monotonic()
    raw_version, raw = snapshot(spark, raw_path)
    clean_version, clean = snapshot(spark, clean_path)
    pinned = time.monotonic()
    if raw is None or clean is None:
        return None
    raw = within(raw.where(F.col('replay_run_id') == cutoff['replay_run_id'])
                 .selectExpr('behavior_partition partition', 'behavior_offset offset', 'event_id'), bounds)
    clean = within(clean.where(F.col('replay_run_id') == cutoff['replay_run_id'])
                   .selectExpr('behavior_partition partition', 'behavior_offset offset', 'event_id',
                               'clean_partition', 'clean_offset', 'judge_result'), bounds)
    if source_coverage is None:
        source_coverage = positions(source, bounds)
    with cached_clean(clean):
        matched = exact_rows_match(source, raw, clean)
        compared = time.monotonic()
        if not matched:
            print('DATA09_COVERAGE_TIMING ' + json.dumps({
                'matched': False, 'pin_ms': round((pinned-entered)*1000, 2),
                'compare_ms': round((compared-pinned)*1000, 2),
                'versions': [raw_version, clean_version]}), flush=True)
            return None
        required = {row.clean_partition: row.end for row in clean.groupBy('clean_partition').agg(
            (F.max('clean_offset') + 1).alias('end')).collect()}
        commits = consumer.committed([TopicPartition(refined, part) for part in required], timeout=10) if required else []
        redis_ready = ({part.partition for part in commits} == set(required)
                       and all(not part.error and part.offset >= required[part.partition] for part in commits))
        print('DATA09_COVERAGE_TIMING ' + json.dumps({
            'matched': True, 'redis_ready': redis_ready,
            'pin_ms': round((pinned-entered)*1000, 2),
            'compare_ms': round((compared-pinned)*1000, 2),
            'redis_check_ms': round((time.monotonic()-compared)*1000, 2),
            'versions': [raw_version, clean_version]}), flush=True)
        if not redis_ready:
            return None
    return {
        'replay_run_id': cutoff['replay_run_id'], 'complete_before_utc': cutoff['boundary_time_utc'],
        'boundary_id': cutoff['boundary_id'], 'all_stages_drained': True, 'coverage_checked': True,
        'coverage_mode': MODE, 'source_end_offsets': bounds,
        'source_offset_ranges': {str(row['partition']): row['offset_ranges'] for row in source_coverage},
        # Exact equality above proves these equal to the original source ranges.
        'raw_coverage': [dict(row, offset_ranges=[list(pair) for pair in row['offset_ranges']]) for row in source_coverage],
        'clean_coverage': [dict(row, offset_ranges=[list(pair) for pair in row['offset_ranges']]) for row in source_coverage],
        'redis_group': os.environ['BOUNDARY_REDIS_GROUP'],
        'redis_refined_offsets': {str(part.partition): part.offset for part in commits},
        'delta_versions': {'behavior_raw': raw_version, 'silver_behavior': clean_version},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('record', type=json.loads)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.exists():
        old = json.loads(args.output.read_text())
        if old['boundary_id'] != args.record['boundary_id']:
            raise ValueError('Existing pinned snapshot belongs to another cutoff')
        return
    record = args.record
    run, topic = record['replay_run_id'], record['behavior_topic']
    bootstrap = os.environ['BOUNDARY_KAFKA']
    refined = os.environ['BOUNDARY_REFINED_TOPIC']
    starts = json.loads(os.environ['BOUNDARY_START_OFFSETS'])
    ends = record['behavior_end_offsets']
    if set(starts) != set(ends) or any(type(starts[p]) is not int or not 0 <= starts[p] <= ends[p] for p in ends):
        raise ValueError('Invalid run start offsets for the boundary partitions')
    bounds = {p: [starts[p], end] for p, end in ends.items()}
    raw_path = f"{os.environ['BOUNDARY_BRONZE_ROOT'].rstrip('/')}/{run}/bronze_behavior"
    clean_path = f"{os.environ['DATA06_SILVER_DELTA_URI'].rstrip('/')}/{run}/silver_behavior"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    spark = spark_session(args.output.parent)
    try:
        with closing(Consumer({'bootstrap.servers': bootstrap, 'group.id': os.environ['BOUNDARY_REDIS_GROUP'],
                               'enable.auto.commit': False, 'isolation.level': 'read_committed'})) as consumer:
            for key, (start, end) in bounds.items():
                low, high = consumer.get_watermark_offsets(TopicPartition(topic, int(key)), timeout=10)
                if low > start or high < end:
                    raise ValueError('Kafka no longer retains the whole cutoff range')
            source = (spark.read.format('kafka').option('kafka.bootstrap.servers', bootstrap)
                      .option('kafka.isolation.level', 'read_committed')
                      .option('failOnDataLoss', 'true')
                      .option('assign', json.dumps({topic: [int(key) for key in bounds]}))
                      .option('startingOffsets', json.dumps({topic: starts}))
                      .option('endingOffsets', json.dumps({topic: ends}))
                      .load().select('partition', 'offset', F.get_json_object(
                          F.col('value').cast('string'), '$.event_id').alias('event_id')).persist())
            try:
                if source.where('event_id IS NULL').limit(1).count():
                    raise ValueError('Committed Kafka action has no event ID')
                start = time.monotonic()
                source_coverage = positions(source, bounds)
                print('DATA09_SOURCE_COVERAGE ' + json.dumps({
                    'prepare_ms': round((time.monotonic()-start)*1000, 2),
                    'rows': sum(row['rows'] for row in source_coverage)}), flush=True)
                first = True
                while first or time.monotonic() - start < int(os.environ.get('BOUNDARY_WAIT_SECONDS', '1800')):
                    first = False
                    document = prove(spark, record, bounds, source, raw_path, clean_path, consumer, refined, source_coverage)
                    if document is not None:
                        pin(args.output, document)
                        return
                    print('Waiting for Spark, Redis and Delta coverage', flush=True)
                    time.sleep(10)
                raise TimeoutError('The downstream pipeline did not cover this boundary before the deadline')
            finally:
                source.unpersist(blocking=True)
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
