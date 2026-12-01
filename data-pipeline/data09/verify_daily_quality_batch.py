"""Exercise the local gate and read back its Delta audit after a retry."""
import json
import sys
from pathlib import Path

import yaml

from daily_quality_batch import (HERE, distribution_rows, downstream_allowed,
                                 soda_rows, write_audit)
from verify_tools import spark_session


def main(root):
    root.mkdir(parents=True)
    spark = spark_session(root)
    spark.sparkContext.setLogLevel('ERROR')
    try:
        event = spark.sql("""
            SELECT '2019-Nov.csv.gz:0' AS event_id, '2019-Nov.csv.gz' AS source,
              0L AS event_seq, timestamp'2019-11-17 00:00:00' AS event_time,
              'view' AS event_type, 1L AS product_id, 2L AS user_id
        """)
        audit = root / 'quality_check_results'
        cases = {}
        for case, expected in [('normal', 'pass'), ('violation', 'violation'),
                               ('sql_error', 'execution_error'), ('missing_check', 'missing_check'),
                               ('replacement_check', 'missing_check'), ('warning', 'warning')]:
            contract = yaml.safe_load((HERE / 'events_contract.yaml').read_text())
            if case == 'sql_error':
                contract['checks'][1]['failed_rows']['expression'] = 'unavailable_column > 0'
            if case == 'missing_check':
                del contract['checks'][1]
            if case == 'replacement_check':
                contract['checks'][1]['failed_rows']['name'] = 'replacement_check'
            path = root / f'{case}.yaml'
            path.write_text(yaml.safe_dump(contract, sort_keys=False), encoding='utf-8')
            data = event.unionByName(event) if case == 'violation' else event
            rows = soda_rows(spark, data, path)
            if case == 'warning':
                metrics = dict.fromkeys(('category_id_null_rate', 'category_code_null_rate',
                                         'brand_null_rate', 'price_null_rate', 'zero_price_rate',
                                         'session_p99_seconds'), 0)
                metrics['brand_null_rate'] = 1
                limits = {key: {'max': 0, 'severity': 'warning'} for key in metrics}
                rows.extend(distribution_rows(metrics, limits))
            assert expected in {row[3] for row in rows}, (case, rows)
            allowed = downstream_allowed(rows)
            assert allowed == (case in {'normal', 'warning'}), (case, rows)
            cases[case] = {'result': expected, 'downstream_allowed': allowed, 'audit_rows': len(rows)}
            records = [(case, 1, *row) for row in rows]
            write_audit(spark, audit, records)
            if case == 'warning':
                write_audit(spark, audit, records)
        actual = {row['run_id']: row['count'] for row in (
            spark.read.format('delta').load(str(audit)).groupBy('run_id').count().collect())}
        assert actual == {case: result['audit_rows'] for case, result in cases.items()}, actual
        (root / 'verification.json').write_text(json.dumps(cases, indent=2) + '\n', encoding='utf-8')
    finally:
        spark.stop()


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve())
