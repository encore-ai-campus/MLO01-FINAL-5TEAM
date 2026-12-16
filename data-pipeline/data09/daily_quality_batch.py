"""Check a UTC day and persist check-level results before returning the gate status."""
import argparse
import json
from collections import Counter
from hashlib import sha256
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import perf_counter

from delta.tables import DeltaTable
from pyspark.sql import functions as F
from soda_core.contracts import verify_contract_locally
from soda_sparkdf import SparkDataFrameDataSource
import yaml

from quality_gate import peak_process_tree
from verify_tools import spark_session
from event_schema import legacy_event_columns
from quality_summary import DEFAULT_LIMITS, check_row, summarize_checks, load_distribution_limits


HERE = Path(__file__).parent
AUDIT_SCHEMA = (
    'run_id string, attempt int, check_id string, metric_json string, '
    'failure_threshold string, result string, severity string'
)
NULL_FIELDS = ('category_id', 'category_code', 'brand', 'price')


def source_required_rows(data):
    """Replay requires file/row/user; interactive actions require browser identity."""
    replay = F.col('_action_source') == 'replay'
    interactive = F.col('_action_source').isin('web', 'loadtest')
    empty = lambda name: F.col(name).isNull() | (F.trim(F.col(name).cast('string')) == '')
    conditions = {
        'source_present': replay & empty('source'),
        'event_seq_present': replay & (F.col('event_seq').isNull() | (F.col('event_seq') < 0)),
        'user_id_present': replay & empty('user_id'),
        'source_identity_contract': (
            F.col('_action_source').isNull()
            | ~F.col('_action_source').isin('replay', 'web', 'loadtest')
            | (interactive & (empty('raw_session_id') | empty('event_id')))
        ),
    }
    counts = data.agg(*[F.sum(F.when(c, 1).otherwise(0)).alias(n)
                       for n,c in conditions.items()]).first().asDict()
    return {name:check_row(name, {'failed_rows_count':value or 0},
                          'replay file/row/user; web/loadtest raw_session_id and event_id; known source',
                          'violation' if value else 'pass')
            for name,value in counts.items()}


def soda_rows(spark, data, contract):
    required = set((HERE / 'required_event_checks.txt').read_text().split())
    source = SparkDataFrameDataSource.from_existing_session(session=spark, name='local_spark')
    data.createOrReplaceGlobalTempView('events_good')
    try:
        definition = yaml.safe_load(contract.read_text())
        if definition['dataset'] != 'local_spark/default/events_good':
            raise ValueError('The daily contract must target events_good')
        limits = {config['name']: config.get('threshold', {'must_be': 0})
                  for group in [definition, *definition.get('columns', [])]
                  for entry in group.get('checks', []) for config in entry.values()}
        definition['dataset'] = 'local_spark/global_temp/events_good'
        with TemporaryDirectory() as temp:
            active_contract = Path(temp) / 'contract.yaml'
            active_contract.write_text(yaml.safe_dump(definition, sort_keys=False), encoding='utf-8')
            result = verify_contract_locally(data_sources=[source], contract_file_path=str(active_contract), publish=False)
        checks = [check for item in result.contract_verification_results for check in item.check_results]
        counts = Counter(check.check.name for check in checks)
        rows = {}
        for check in checks:
            if counts[check.check.name] != 1 or check.is_excluded or check.is_not_evaluated:
                continue
            outcome = 'pass' if check.is_passed else 'warning' if check.is_warned else 'violation'
            severity = 'warning' if check.is_warned and check.check.name not in required else 'block'
            if outcome == 'warning' and severity == 'block':
                outcome = 'violation'
            rows[check.check.name] = check_row(
                check.check.name, check.diagnostic_metric_values,
                json.dumps(limits[check.check.name], sort_keys=True), outcome, severity)
        for name in required - rows.keys():
            rows[name] = check_row(name, None, 'one evaluated check with this ID', 'missing_check')
        if result.get_errors_str() or set(counts) - required:
            rows['soda_execution'] = check_row('soda_execution', {
                'errors': result.get_errors_str(), 'unexpected_ids': sorted(set(counts) - required),
            }, 'no execution error or unexpected ID', 'execution_error')
        rows.update(source_required_rows(data))
        return list(rows.values())
    except Exception as error:
        return [check_row('soda_execution', str(error), 'successful Soda scan', 'execution_error'),
                *[check_row(name, None, 'one evaluated check with this ID', 'missing_check')
                  for name in sorted(required)]]


def distribution(spark, data):
    fields = [F.avg(F.col(name).isNull().cast('double')).alias(f'{name}_null_rate') for name in NULL_FIELDS]
    metrics = data.agg(*fields, F.count('*').alias('event_count'),
                       F.avg(F.coalesce(F.col('price') == 0, F.lit(False)).cast('double')).alias('zero_price_rate')).first().asDict()
    session_lengths = spark.sql("""
        WITH ordered AS (
            SELECT *, lag(event_time) OVER (
                PARTITION BY user_id ORDER BY event_time, source, event_seq
            ) AS previous_time
            FROM global_temp.events_good WHERE user_id IS NOT NULL AND event_time IS NOT NULL
        ), numbered AS (
            SELECT *, sum(CASE WHEN previous_time IS NULL OR
                event_time > previous_time + INTERVAL 30 MINUTES THEN 1 ELSE 0 END) OVER (
                PARTITION BY user_id ORDER BY event_time, source, event_seq ROWS UNBOUNDED PRECEDING
            ) AS session_number
            FROM ordered
        ), sessions AS (
            SELECT user_id, session_number, timestampdiff(SECOND, min(event_time), max(event_time)) AS duration
            FROM numbered GROUP BY user_id, session_number
        )
        SELECT count(*) AS session_count, percentile_approx(duration, 0.99) AS session_p99_seconds
        FROM sessions
    """).first().asDict()
    return {**metrics, **session_lengths}


def distribution_rows(metrics, limits):
    names = {f'{name}_null_rate' for name in NULL_FIELDS} | {'zero_price_rate', 'session_p99_seconds'}
    if set(limits) != names or any(
        rule['severity'] not in {'block', 'warning'} for rule in limits.values()
    ):
        raise ValueError('Configure a limit and a block/warning severity for every distribution check')
    for name, rule in limits.items():
        value, maximum, severity = metrics[name], rule['max'], rule['severity']
        outcome = 'pass' if value is not None and value <= maximum else (
            'warning' if severity == 'warning' else 'violation')
        yield check_row(name, value, f'> {maximum}; null also fails', outcome, severity)


def write_audit(spark, path, records):
    source = spark.createDataFrame(records, AUDIT_SCHEMA)
    if DeltaTable.isDeltaTable(spark, str(path)):
        target = DeltaTable.forPath(spark, str(path))
        (target.alias('t').merge(source.alias('s'),
            't.run_id = s.run_id AND t.attempt = s.attempt AND t.check_id = s.check_id')
         .whenMatchedUpdateAll().whenNotMatchedInsertAll().execute())
    else:
        source.write.format('delta').mode('errorifexists').save(str(path))


def downstream_allowed(rows):
    return bool(rows) and all(row[3] in {'pass', 'warning'} for row in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, help='Parquet file or pinned Delta table of replay events')
    parser.add_argument('--delta-version', type=int)
    parser.add_argument('--day', type=date.fromisoformat, required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--attempt', type=int, default=1)
    parser.add_argument('--contract', type=Path, default=HERE / 'events_contract.yaml')
    parser.add_argument('--limits', type=Path, default=DEFAULT_LIMITS,
                        help='PM-confirmed distribution warning limits (2026-12-03); override explicitly for a reviewed profile')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--audit', type=Path)
    parser.add_argument('--snapshot-id')
    parser.add_argument('--publish-bucket')
    parser.add_argument('--publication-root')
    args = parser.parse_args()
    try:
        distribution_limits = load_distribution_limits(args.limits)
    except (OSError, ValueError) as error:
        parser.error(f'Invalid distribution limits: {error}')
    if any((args.snapshot_id, args.publish_bucket, args.publication_root)) and not (
        args.snapshot_id and args.publish_bucket and args.publication_root and args.delta_version is not None
    ):
        parser.error('Publication requires snapshot-id, publish-bucket, publication-root and delta-version')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    spark = spark_session(output)
    spark.sparkContext.setLogLevel('ERROR')
    started = perf_counter()
    samples, done = [], Event()
    sampler = Thread(target=peak_process_tree, args=(done, samples))
    sampler.start()
    try:
        data = (spark.read.parquet(args.input) if args.delta_version is None else spark.read
                .format('delta').option('versionAsOf', args.delta_version).load(args.input))
        data = data.withColumn('_action_source', F.col('source') if 'source_file' in data.columns else F.lit('replay'))
        data = legacy_event_columns(data)
        data = data.where((F.col('event_time') >= F.lit(str(args.day)).cast('timestamp'))
                          & (F.col('event_time') < F.lit(str(args.day + timedelta(days=1))).cast('timestamp')))
        data = data.persist()
        rows = soda_rows(spark, data, args.contract)
        metrics = {}
        try:
            metrics = distribution(spark, data)
            rows.extend(distribution_rows(metrics, distribution_limits))
        except Exception as error:
            rows.append(check_row('distribution_execution', str(error), 'successful distribution scan', 'execution_error'))
        audit = args.audit or output / 'quality_check_results'
        write_audit(spark, audit, [(args.run_id, args.attempt, *row) for row in rows])
        elapsed = perf_counter() - started
        if args.publish_bucket:
            import boto3
            from mlops.quality_publication import publish_audit
            result = summarize_checks(rows, elapsed, max(samples, default=0))
            publish_audit(spark, args.publication_root, boto3.client('s3'), args.publish_bucket,
                          args.run_id, args.snapshot_id, 'daily_quality', args.attempt, result,
                          delta_versions={'silver_behavior': args.delta_version})
    finally:
        done.set()
        sampler.join()
        spark.stop()
    allowed = downstream_allowed(rows)
    report = {
        'run_id': args.run_id, 'attempt': args.attempt, 'utc_day': str(args.day), 'input': args.input,
        'delta_version': args.delta_version, 'elapsed_seconds': round(elapsed, 3),
        'distribution_limits': distribution_limits,
        'distribution_limits_sha256': sha256(json.dumps(distribution_limits, sort_keys=True,
            separators=(',', ':')).encode('utf-8')).hexdigest(),
        'distribution_limits_path': str(args.limits.resolve()),
        'peak_process_tree_rss_bytes': max(samples, default=0), 'metrics': metrics,
        'check_rows': [dict(zip(('check_id', 'measurement', 'failure_threshold', 'result', 'severity'),
                               (row[0], json.loads(row[1]), *row[2:]))) for row in rows],
        'downstream_allowed': allowed,
    }
    (output / 'verification.json').write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return int(not allowed)


if __name__ == '__main__':
    raise SystemExit(main())
