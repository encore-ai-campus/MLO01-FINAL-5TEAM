"""Dedicated Kafka-to-Delta feedback worker for the local interface draft."""
import argparse
import json
import re
from functools import reduce
from operator import and_
from pathlib import Path

from pyspark.sql import Window, functions as F

from delta_contract import FEEDBACK, feedback_rows
from refined import delta_exists, delta_merge, kafka_stream, run_query
from stream import spark_session
from checkpoint_paths import selected_checkpoint
from feedback_storage import ensure_exploration_column, feedback_table, pin_feedback_storage, selected_table_name


FIELDS = {
    'log_id': 'string', 'request_id': 'string', 'replay_run_id': 'string', 'source': 'string',
    'log_type': 'string', 'event_time': 'string', 'replay_time': 'string',
    'user_id': 'string', 'session_id': 'string', 'model_version': 'string',
    'feature_as_of': 'string', 'feature_revision': 'string',
    'product_id': 'long', 'position': 'int', 'impression_id': 'string',
    'prediction_id': 'string', 'prediction_probability': 'double',
}
SCHEMA = ', '.join(f'{name} {dtype}' for name, dtype in FIELDS.items())
TIME_FIELDS = ('event_time', 'replay_time', 'feature_as_of')
SOURCES = ('replay', 'human_demo', 'load_test')
FAIL_AFTER_DELTA = 'INJECTED_FEEDBACK_FAILURE_AFTER_DELTA'


def parse(frame):
    parsed = (frame.withColumn('record', F.from_json('value', SCHEMA, {'mode': 'FAILFAST'}))
              .select('partition', 'offset', 'broker_ms', 'key', 'record.*'))
    for field in TIME_FIELDS:
        parsed = parsed.withColumn(field, F.to_timestamp(field))
    return normalize_replay_run(parsed)


def normalize_replay_run(rows):
    run = F.col('replay_run_id')
    return rows.withColumn('replay_run_id', F.when(F.length(F.trim(run)) > 0, run))


def matching_fields(left, right, fields):
    return reduce(and_, (
        F.col(f'{left}.{name}').eqNullSafe(F.col(f'{right}.{name}'))
        for name in fields
    ))


def validate(rows):
    required = ('log_id', 'request_id', 'session_id', 'model_version', 'feature_revision')
    common = (F.col('key') == F.col('log_id')) & F.col('source').isin(*SOURCES)
    for name in required:
        common = common & (F.length(F.trim(name)) > 0)
    for name in TIME_FIELDS:
        common = common & F.col(name).isNotNull()
    product = (F.col('product_id') > 0) & (F.col('position') > 0)
    no_prediction = F.col('prediction_id').isNull() & F.col('prediction_probability').isNull()
    impression = ((F.col('log_type') == 'impression') & product & no_prediction
                  & F.col('impression_id').isNull())
    click = ((F.col('log_type') == 'click') & product & no_prediction & (F.length(F.trim('impression_id')) > 0))
    prediction = ((F.col('log_type') == 'prediction') & (F.length(F.trim('prediction_id')) > 0)
                  & F.col('prediction_probability').between(0.0, 1.0)
                  & F.col('product_id').isNull() & F.col('position').isNull() & F.col('impression_id').isNull())
    if rows.where(~F.coalesce(common & (impression | click | prediction), F.lit(False))).take(1):
        raise ValueError('Invalid feedback record or Kafka key')


def validate_modern_feedback(modern):
    # Only replay predictions can identify a visit without a browser session.
    replay_visit = ((F.col('source') == 'replay') & (F.col('log_type') == 'prediction')
                    & F.col('raw_session_id').isNull())
    for field in ('replay_run_id', 'event_id', 'session_id'):
        replay_visit = replay_visit & F.col(field).rlike(r'\S')
    replay_visit = replay_visit & (F.trim('replay_run_id') != 'no_replay')
    exploration = ((F.col('schema_version') == '3') & F.col('is_exploration').eqNullSafe(True)
                   & (F.col('source') == 'web') & F.col('log_type').isin('impression', 'click')
                   & F.col('position').between(1, 10) & F.col('product_id').rlike(r'\S')
                   & F.col('request_id').rlike(r'\S') & F.col('rec_model_version').rlike(r'\S')
                   & ~F.col('is_fallback').eqNullSafe(True)
                   & F.when(F.col('log_type') == 'click', F.col('impression_id').rlike(r'\S'))
                      .otherwise(F.col('impression_id').isNull() & F.col('is_fallback').eqNullSafe(False)))
    valid = ((F.col('schema_version').isin('1', '2') | exploration) & F.col('log_id').isNotNull() & F.col('event_time_utc').isNotNull()
             & F.col('replay_time_utc').isNotNull()
             & F.col('produced_at_utc').isNotNull()
             & (F.col('raw_session_id').rlike(r'\S') | replay_visit)
             & F.col('log_type').isin('impression', 'click', 'prediction'))
    prediction = modern.where("log_type = 'prediction'")
    if prediction.where(~F.coalesce(
            F.col('log_id').eqNullSafe(F.col('prediction_id')) & F.col('prediction_id').isNotNull()
            & F.col('request_id').isNull(), F.lit(False))).take(1):
        raise ValueError('Prediction feedback requires log_id=prediction_id and request_id=null')
    if modern.where(~F.coalesce(valid, F.lit(False))).take(1):
        raise ValueError('Invalid feedback record for the 9.6 table')


def merge_feedback(rows, path, keys):
    """Prune only by actual identity columns. Retries can have new Kafka offsets."""
    from delta.tables import DeltaTable

    # Materialize the deduplicated input once so the filter and MERGE agree.
    cached = rows.persist()
    try:
        sample = cached.select(*keys).take(129)
        if not sample:
            return
        if len(sample) > 128 or any(
                value is None or len(value) > 256 for row in sample
                for value in (row.log_id, row.replay_run_id or '')):
            return delta_merge(cached, path, keys)
        runs = {row.replay_run_id for row in sample}
        run = F.col('t.replay_run_id')
        scope = run.isNull() if None in runs else F.lit(False)
        if runs - {None}:
            scope = scope | run.isin(sorted(runs - {None}))
        scope = scope & F.col('t.log_id').isin(sorted({row.log_id for row in sample}))
        condition = scope & matching_fields('t', 's', keys)
        (DeltaTable.forPath(rows.sparkSession, str(path)).alias('t')
         .merge(cached.alias('s'), condition).whenNotMatchedInsertAll().execute())
    finally:
        cached.unpersist()


def write_feedback(batch, path):
    canonical = normalize_replay_run(feedback_rows(batch))
    validate_modern_feedback(canonical.where('schema_version IS NOT NULL'))
    keys = ('replay_run_id', 'log_id')
    rank = Window.partitionBy(*keys).orderBy('feedback_partition', 'feedback_offset')
    rows = canonical.withColumn('_n', F.row_number().over(rank)).where('_n = 1').drop('_n')
    # Existing feedback tables predate these optional exposure fields. Evolve
    # only this single-writer table; keep all older rows readable with NULLs.
    if delta_exists(batch.sparkSession, path):
        existing = set(batch.sparkSession.read.format('delta').load(str(path)).columns)
        additions = [f'`{name}` {FEEDBACK[name]}' for name in (
            'feature_read_at', 'interest_day_revisions', 'interest7d_as_of_at', 'is_exploration') if name not in existing]
        if additions:
            quoted = str(path).replace('`', '``')
            batch.sparkSession.sql(f"ALTER TABLE delta.`{quoted}` ADD COLUMNS ({', '.join(additions)})")
        return merge_feedback(rows, path, keys)
    delta_merge(rows, path, keys)


def ingest(spark, args, root):
    checkpoint = selected_checkpoint(spark, root, 'checkpoint', namespace='feedback')
    table = feedback_table(root, 'logs')
    destination = feedback_table(root, selected_table_name())
    if delta_exists(spark, destination):
        ensure_exploration_column(spark, destination)
    source = kafka_stream(spark, args, args.topic)

    def process(batch, batch_id):
        rows = parse(batch.where(F.get_json_object('value', '$.schema_version').isNull())).persist()
        try:
            if rows.isEmpty():
                write_feedback(batch, destination)
                if args.fail_after_delta and not batch.isEmpty():
                    raise RuntimeError(FAIL_AFTER_DELTA)
                return
            validate(rows)
            hashed = rows.withColumn('payload_hash', F.sha2(
                F.to_json(F.struct(*FIELDS), {'ignoreNullFields': 'false'}), 256))
            key_fields = ('replay_run_id', 'log_id')
            conflict = (hashed.groupBy(*key_fields).agg(F.countDistinct('payload_hash').alias('hashes'))
                        .where('hashes > 1').take(1))
            if conflict:
                raise ValueError('Conflicting payload for the same feedback log ID')
            window = Window.partitionBy(*key_fields).orderBy('partition', 'offset')
            canonical = (hashed.withColumn('first_copy', F.row_number().over(window))
                         .where('first_copy = 1').drop('first_copy', 'key'))
            if delta_exists(spark, table):
                existing = spark.read.format('delta').load(str(table)).select(
                    *key_fields, F.col('payload_hash').alias('stored_hash'))
                matches = canonical.alias('new').join(existing.alias('old'),
                    matching_fields('new', 'old', key_fields))
                if matches.where(F.col('new.payload_hash') != F.col('old.stored_hash')).take(1):
                    raise ValueError('Conflicting payload for the same feedback log ID')
            delta_merge(canonical, table, key_fields)
            write_feedback(batch, destination)
            if args.fail_after_delta:
                raise RuntimeError(FAIL_AFTER_DELTA)
            print(f'FEEDBACK_COMMITTED batch={batch_id}', flush=True)
        finally:
            rows.unpersist()

    run_query(source, checkpoint, process, args)


def inspect(spark, root):
    if delta_exists(spark, feedback_table(root, selected_table_name())):
        modern = spark.read.format('delta').load(str(feedback_table(root, selected_table_name()))).where('schema_version IS NOT NULL')
        if not modern.isEmpty():
            for row in link_feedback(modern).select('replay_run_id', 'source', 'log_id',
                    'matched_impression', 'matched_prediction_id').toLocalIterator():
                print('FEEDBACK_JOIN ' + json.dumps(row.asDict(), default=str), flush=True)
            return
    rows = spark.read.format('delta').load(str(feedback_table(root, 'logs')))
    context = ('replay_run_id', 'request_id', 'source', 'session_id')
    click = rows.where("log_type = 'click'").alias('c')
    impression = rows.where("log_type = 'impression'").alias('i')
    prediction = rows.where("log_type = 'prediction'").alias('p')
    click_key = matching_fields('c', 'i', (*context, 'product_id', 'position'))
    linked = (click.join(impression, (F.col('c.impression_id') == F.col('i.log_id'))
                         & click_key, 'left')
              .select('c.*', F.col('i.log_id').alias('matched_impression')))
    predictions = prediction.select(*context, F.col('prediction_id').alias('matched_prediction_id'))
    linked = (linked.alias('c').join(predictions.alias('p'), matching_fields('c', 'p', context), 'left')
              .select('c.*', 'p.matched_prediction_id'))
    for row in rows.select(*FIELDS, 'partition', 'offset').orderBy('replay_run_id', 'log_id').toLocalIterator():
        print('FEEDBACK_ROW ' + json.dumps(row.asDict(recursive=True), default=str), flush=True)
    for row in linked.select('replay_run_id', 'source', 'log_id', 'matched_impression',
                             F.col('matched_prediction_id').alias('prediction_id')).orderBy(
            'replay_run_id', 'log_id').toLocalIterator():
        print('FEEDBACK_JOIN ' + json.dumps(row.asDict()), flush=True)


def link_feedback(rows):
    """The prediction request_id is NULL; the exposure owns the prediction link."""
    context = ('replay_run_id', 'source')
    clicks = rows.where("log_type='click'").alias('c')
    impressions = rows.where("log_type='impression'").alias('i')
    linked = clicks.join(impressions,
        (F.col('c.impression_id') == F.col('i.log_id'))
        & matching_fields('c', 'i', (*context, 'raw_session_id')), 'left').select(
            'c.*', F.col('i.log_id').alias('matched_impression'),
            F.col('i.prediction_id').alias('exposure_prediction_id'))
    predictions = rows.where("log_type='prediction'").select(
        *context, 'prediction_id').alias('p')
    return linked.alias('c').join(predictions,
        (F.col('c.exposure_prediction_id') == F.col('p.prediction_id'))
        & matching_fields('c', 'p', context), 'left').select(
            'c.*', F.col('p.prediction_id').alias('matched_prediction_id'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--feedback-stage', choices=('ingest', 'inspect'), required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--topic', required=True)
    parser.add_argument('--kafka', default='kafka:9092')
    parser.add_argument('--batch-size', type=int, default=1000)
    parser.add_argument('--continuous', action='store_true')
    parser.add_argument('--trigger', default='30 seconds')
    parser.add_argument('--fail-after-delta', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'[a-z0-9-]+', args.run_id) or args.batch_size <= 0:
        parser.error('Use a lowercase run ID and a positive batch size')
    args.benchmark_progress = False
    root = Path('/state') / 'feedback' / args.run_id
    pin_feedback_storage(root, args.topic, create=args.feedback_stage == 'ingest')
    spark = spark_session(f'data-feedback-{args.feedback_stage}')
    try:
        if args.feedback_stage == 'ingest':
            ingest(spark, args, root)
        else:
            inspect(spark, root)
    finally:
        spark.stop()
