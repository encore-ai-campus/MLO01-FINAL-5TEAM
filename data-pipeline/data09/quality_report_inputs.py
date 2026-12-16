"""Save local quality report evidence and existing Redis/Delta comparisons to Delta."""
import argparse
import csv
import json
from pathlib import Path

from delta.tables import DeltaTable
from pyspark.sql import functions as F

from verify_tools import spark_session


MONTHS = ('2019-Oct', '2019-Nov', '2019-Dec')


def save(table, output, name):
    table.write.format('delta').mode('errorifexists').save(str(output / name))


def read_events(spark, folder, suffix):
    data = spark.read.parquet(*(str(folder / f'{month}{suffix}.parquet') for month in MONTHS))
    return data.withColumnRenamed('source', 'source_file').withColumnRenamed('event_seq', 'source_row')


def monthly_sessions(spark, sample):
    sample.createOrReplaceTempView('sample_events')
    return spark.sql("""
        WITH ordered AS (
            SELECT user_id, event_time, event_type, source_file, source_row,
                lag(event_time) OVER (
                    PARTITION BY user_id ORDER BY event_time, source_file, source_row
                ) AS previous_time
            FROM sample_events WHERE user_id IS NOT NULL
        ), numbered AS (
            SELECT *, sum(CASE WHEN previous_time IS NULL OR
                event_time > previous_time + INTERVAL 30 MINUTES THEN 1 ELSE 0 END) OVER (
                PARTITION BY user_id ORDER BY event_time, source_file, source_row ROWS UNBOUNDED PRECEDING
            ) AS session_number
            FROM ordered
        ), sessions AS (
            SELECT date_trunc('month', min(event_time)) AS month,
                count_if(event_type = 'purchase') > 0 AS bought
            FROM numbered GROUP BY user_id, session_number
        ), counts AS (
            SELECT month, count(*) AS sessions, count_if(bought) AS purchase_sessions,
                count_if(NOT bought) AS nonpurchase_sessions
            FROM sessions GROUP BY month
        ), users AS (
            SELECT date_trunc('month', event_time) AS month, count(DISTINCT user_id) AS users
            FROM sample_events GROUP BY 1
        )
        SELECT month, users, sessions, purchase_sessions, nonpurchase_sessions
        FROM counts JOIN users USING (month) ORDER BY month
    """)


def category_changes(events):
    latest = (events.where(F.col('category_id').isNotNull())
              .withColumn('month', F.date_trunc('month', 'event_time'))
              .groupBy('month', 'product_id')
              .agg(F.max_by('category_id', F.struct('event_time', 'source_file', 'source_row')).alias('category_id')))
    pairs = latest.alias('before').join(latest.alias('after'), F.expr(
        'before.product_id = after.product_id AND before.month + INTERVAL 1 MONTH = after.month'))
    return (pairs.groupBy(F.col('before.month').alias('previous_month'), F.col('after.month').alias('month'))
            .agg(F.count('*').alias('common_products'),
                 F.count_if(F.col('before.category_id') != F.col('after.category_id')).alias('changed_products'))
            .withColumn('changed_rate', F.col('changed_products') / F.col('common_products')).orderBy('month'))


def trace_rows(file, marker):
    with file.open(encoding='utf-8') as lines:
        for line in lines:
            if line.startswith(marker):
                yield json.loads(line[len(marker):])


def sync_rows(folder, report):
    for run in report['runs']:
        run_id = run['run_id']
        offline = {}
        for _, _, user, value in trace_rows(folder / f'{run_id}-inspect.log', 'DATA06_DELTA_REVISION '):
            key = (user, value['origin_partition'], int(value['origin_offset']))
            offline[key] = value
        for _, _, user, ack_ms, value in trace_rows(folder / f'{run_id}-live-redis.log', 'DATA06_REDIS_REVISION '):
            partition, offset = value['origin_partition'], int(value['origin_offset'])
            offline_value = offline.pop((user, partition, offset), None)
            yield (run_id, str(user), partition, offset, ack_ms, json.dumps(value, sort_keys=True),
                   offline_value is not None, value == offline_value)
        for user, partition, offset in offline:
            yield run_id, str(user), partition, offset, None, None, False, False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('sample', 'categories', 'sync', 'parity', 'reconciliation', 'output'):
        parser.add_argument(f'--{name}', type=Path, required=True)
    parser.add_argument('--category-scope', choices=('full', 'sample'), required=True)
    parser.add_argument('--resume', action='store_true', help='Reuse already saved inputs from the same run')
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    spark = spark_session(output)
    spark.sparkContext.setLogLevel('ERROR')
    try:
        if not (args.resume and DeltaTable.isDeltaTable(spark, str(output / 'monthly_sessions'))):
            month_counts = monthly_sessions(spark, read_events(spark, args.sample, '-sample'))
            save(month_counts.withColumn('input_scope', F.lit('2% shared user sample')), output, 'monthly_sessions')
        if not (args.resume and DeltaTable.isDeltaTable(spark, str(output / 'category_change'))):
            suffix = '' if args.category_scope == 'full' else '-sample'
            categories = category_changes(read_events(spark, args.categories, suffix))
            save(categories.withColumn('input_scope', F.lit(args.category_scope)), output, 'category_change')
        report = json.loads((args.sync / 'verification.json').read_text())
        detail_path = str(output / 'feature_sync_observations')
        if not (args.resume and DeltaTable.isDeltaTable(spark, detail_path)):
            detail = spark.createDataFrame(sync_rows(args.sync, report), (
                'run_id string, user_id string, partition int, offset long, redis_ack_ms long, '
                'redis_value_json string, compared boolean, matches boolean'))
            save(detail, output, 'feature_sync_observations')
        detail = spark.read.format('delta').load(detail_path)
        with args.reconciliation.open(encoding='utf-8', newline='') as file:
            reconciliation = list(csv.DictReader(file))
        summary = {
            'monthly_sessions': [row.asDict() for row in spark.read.format('delta').load(str(output / 'monthly_sessions')).orderBy('month').collect()],
            'category_change': [row.asDict() for row in spark.read.format('delta').load(str(output / 'category_change')).orderBy('month').collect()],
            'feature_sync': [dict(
                run_id=run['run_id'], completed=run['sync']['measured_revisions'],
                over_60_seconds=run['sync']['measured_revisions'] - run['sync']['within_60s'],
                p95_ms=run['sync']['p95_ms'], max_ms=run['sync']['max_ms']) for run in report['runs']],
            'feature_sync_observations': [row.asDict() for row in detail.groupBy('run_id').agg(
                F.count('*').alias('rows'), F.count_if(~F.col('matches')).alias('mismatches')).orderBy('run_id').collect()],
            'reconciliation': reconciliation,
            'boundary_and_feature_checks': json.loads(args.parity.read_text()),
            'reprocessing_group_differences': report['aggregate_differences_by_group'],
        }
        rows = [(name, json.dumps(value, default=str)) for name, value in summary.items()]
        save(spark.createDataFrame(rows, 'evidence string, result_json string'), output, 'report_inputs')
        (output / 'report_inputs.json').write_text(json.dumps(summary, indent=2, default=str) + '\n', encoding='utf-8')
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
