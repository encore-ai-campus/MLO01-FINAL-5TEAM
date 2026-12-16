"""Label stored predictions from pinned feedback and published visit/purchase snapshots."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from completion_guard import completion_document, require_versions, utc
from reco.prediction_labels import classify, replay_timestamp as spark_utc


OUTPUT_SCHEMA = ('replay_run_id string,prediction_id string,request_id string,session_id string,visit_id string,'
    'user_id string,source string,predicted_at timestamp,model_version string,prediction_probability double,'
    'label int,status string,reason string,visit_closed_at timestamp,first_purchase_after_prediction_at timestamp,'
    'complete_before_utc timestamp,snapshot_id string,fixture_only boolean')


def label_group(group, snapshot_id, fixture_only, completed_before):
    _, records = group
    predictions, sessions, purchases = [], [], {}
    for kind, record in records:
        if kind == 'prediction':
            predictions.append(record)
        elif kind == 'session':
            sessions.append(record)
        else:
            at = spark_utc(record['purchase_at_utc'])
            if record['event_id'] in purchases and purchases[record['event_id']] != at:
                raise ValueError('CONFLICTING_PURCHASE_ID')
            purchases[record['event_id']] = at
    if not predictions:
        return
    if len(sessions) > 1:
        raise ValueError('DUPLICATE_VISIT_RESULT')
    visit = None
    if sessions:
        row = sessions[0]
        last = spark_utc(row['last_event_at_utc'])
        visit = {'user_id': str(row['user_id']), 'started_at': spark_utc(row['started_at_utc']),
            'last_event_at': last, 'closed_at': last + timedelta(minutes=30, seconds=1),
            'watermark': min(spark_utc(row['complete_before_utc']), completed_before),
            'complete_before_utc': min(spark_utc(row['complete_before_utc']), completed_before),
            'is_closed': row['label_status'] == 'confirmed', 'has_late_events': bool(row['has_late'])}
    if any(at >= completed_before for at in purchases.values()):
        raise ValueError('FUTURE_PURCHASE_IN_PUBLISHED_SNAPSHOT')
    events = [SimpleNamespace(action=2, ts=at.timestamp()) for at in sorted(purchases.values())]
    for log in predictions:
        at = spark_utc(log['predicted_at'])
        label, status, reason, future = classify(log, at, visit, events,
            has_late_events=bool(visit and visit['has_late_events']))
        yield (log.get('replay_run_id'), log['prediction_id'], log.get('request_id'),
            log.get('session_id'), log.get('session_id'), log.get('user_id'), log['source'], at,
            log.get('model_version'), log.get('prediction_probability'), label, status, reason,
            visit['closed_at'] if status == 'final' else None, future, completed_before, snapshot_id, fixture_only)


def merge_results(spark, frame, output):
    from delta.tables import DeltaTable
    from pyspark.sql import functions as F
    if not DeltaTable.isDeltaTable(spark, output):
        frame.write.format('delta').mode('errorifexists').save(output)
        return
    existing = DeltaTable.forPath(spark, output)
    joined = existing.toDF().alias('t').join(frame.alias('s'),
        F.col('t.replay_run_id').eqNullSafe(F.col('s.replay_run_id')) &
        (F.col('t.prediction_id') == F.col('s.prediction_id')))
    if joined.where(F.col('s.complete_before_utc') < F.col('t.complete_before_utc')).take(1):
        raise ValueError('REFUSE_TO_REGRESS_LABEL_COMPLETION_BOUNDARY')
    if joined.where((F.col('t.status') == 'final') & (F.col('s.status') == 'pending')).take(1):
        raise ValueError('REFUSE_TO_UNCONFIRM_LABEL')
    (existing.alias('t').merge(frame.alias('s'),
        't.replay_run_id <=> s.replay_run_id AND t.prediction_id = s.prediction_id')
     .whenMatchedUpdateAll(condition='t.snapshot_id <> s.snapshot_id')
     .whenNotMatchedInsertAll().execute())


def build(spark, args):
    from pyspark.sql import functions as F
    completed = completion_document(args.completion)
    before = utc(completed['complete_before_utc'])
    manifest = json.loads(Path(args.session_manifest).read_text(encoding='utf-8'))
    require_versions(manifest.get('source_delta_versions'))
    if type(args.feedback_version) is not int or args.feedback_version < 0:
        raise ValueError('PINNED_FEEDBACK_VERSION_REQUIRED')
    if (manifest['replay_run_id'] != completed['replay_run_id'] or
            utc(manifest['complete_before_utc']) != before or
            manifest['source_delta_versions'] != completed['delta_versions'] or
            manifest.get('coverage_checked') is not True):
        raise ValueError('SESSION_SNAPSHOT_AND_COMPLETION_DO_NOT_MATCH')
    fixture_only = bool(args.fixture_only or manifest.get('fixture_only', False))
    feedback = (spark.read.format('delta').option('versionAsOf', args.feedback_version).load(args.feedback_delta)
                .where(F.col('log_type') == 'prediction'))
    required = ['replay_run_id', 'prediction_id', 'request_id', 'session_id', 'user_id', 'source', args.time_column]
    if set(required) - set(feedback.columns):
        raise ValueError('PREDICTION_COLUMNS_MISSING')
    if feedback.where(F.col('prediction_id').isNull() | (F.length(F.trim('prediction_id')) == 0)
                      | F.col('source').isNull() | F.col(args.time_column).isNull()).take(1):
        raise ValueError('INVALID_STORED_PREDICTION')
    def available(*names):
        # A NULL current value is authoritative; do not revive a stale legacy value.
        return next((F.col(name) for name in names if name in feedback.columns), F.lit(None))
    fields = [F.col(name).cast('string').alias(name) for name in required[:-1]]
    logs = feedback.select(*fields, F.col(args.time_column).cast('timestamp').alias('predicted_at'),
        available('conversion_model_version', 'model_version').cast('string').alias('model_version'),
        available('purchase_probability', 'prediction_probability').cast('double').alias('prediction_probability'))
    names = logs.columns
    hashed = logs.withColumn('_signature', F.sha2(F.to_json(F.struct(*names), {'ignoreNullFields':'false'}), 256))
    if (hashed.groupBy('replay_run_id', 'prediction_id').agg(F.countDistinct('_signature').alias('n'))
            .where('n > 1').take(1)):
        raise ValueError('CONFLICTING_STORED_PREDICTION_ID')
    logs = hashed.drop('_signature').dropDuplicates(['replay_run_id','prediction_id'])
    sessions = spark.read.parquet(args.sessions)
    if sessions.where((F.col('complete_before_utc') > F.lit(before)) |
                      (F.col('replay_run_id') != F.lit(completed['replay_run_id']))).take(1):
        raise ValueError('SESSION_SNAPSHOT_OUTSIDE_COMPLETION')
    if (sessions.groupBy('replay_run_id', 'session_id').count().where('count > 1').take(1)):
        raise ValueError('DUPLICATE_VISIT_RESULT')
    purchases = spark.read.parquet(args.purchases)
    if purchases.where((F.col('purchase_at_utc') >= F.lit(before)) |
                       (F.col('replay_run_id') != F.lit(completed['replay_run_id']))).take(1):
        raise ValueError('FUTURE_OR_FOREIGN_PURCHASE_SNAPSHOT')
    identity = {'feedback_delta': args.feedback_delta, 'feedback_version': args.feedback_version,
        'sessions': args.sessions, 'purchases': args.purchases, 'session_manifest': manifest,
        'completion': completed, 'fixture_only': fixture_only}
    snapshot_id = hashlib.sha256(json.dumps(identity, sort_keys=True, default=str).encode()).hexdigest()
    def tagged(frame, kind):
        return frame.rdd.map(lambda row: ((row.replay_run_id or '', row.session_id or ''), (kind, row.asDict())))
    # Materialization is per visit after the distributed shuffle, not for an entire month on the driver.
    inputs = tagged(logs, 'prediction').union(tagged(sessions, 'session')).union(tagged(purchases, 'purchase'))
    rows = inputs.groupByKey(args.partitions).flatMap(
        lambda group: label_group(group, snapshot_id, fixture_only, before))
    result = spark.createDataFrame(rows, OUTPUT_SCHEMA).persist()
    try:
        count = result.count()
        if count != logs.count():
            raise ValueError('PREDICTION_LABEL_COVERAGE_MISMATCH')
        merge_results(spark, result, args.output)
        report = {'complete': True, 'replay_run_id': completed['replay_run_id'], 'snapshot_id': snapshot_id,
            'rows_processed': count, 'output_delta': args.output, 'fixture_only': fixture_only,
            'feedback_delta': args.feedback_delta, 'feedback_delta_version': args.feedback_version,
            'source_delta_versions': completed['delta_versions'], 'complete_before_utc': before.isoformat(),
            'status_counts': [r.asDict() for r in result.groupBy('status','reason').count().collect()],
            'shared_classifier': 'reco.prediction_labels.classify', 'sqlite_database_used': False}
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        return report
    finally:
        result.unpersist()


def main():
    from stream import spark_session
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('feedback-delta','sessions','purchases','session-manifest','completion','output','report'):
        parser.add_argument('--'+name, required=True)
    parser.add_argument('--feedback-version', type=int, required=True)
    parser.add_argument('--time-column', default='replay_time_utc')
    parser.add_argument('--partitions', type=int, default=2)
    parser.add_argument('--fixture-only', action='store_true')
    args = parser.parse_args()
    if args.feedback_version < 0 or args.partitions < 1:
        parser.error('Use nonnegative Delta versions and positive partitions')
    spark = spark_session('data-prediction-outcomes')
    try:
        print(json.dumps(build(spark,args),ensure_ascii=False),flush=True)
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
