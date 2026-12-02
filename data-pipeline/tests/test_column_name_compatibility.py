"""Exercise real Parquet replay and Soda/Delta daily checks across column generations.

Run this file in the Spark/Soda test image. COLUMN_COMPAT_OUTPUT optionally keeps
the machine-readable evidence; normal unittest discovery also runs these tests.
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'data06'), str(ROOT / 'data09')]

from reco.replay_parquet import events_in_order


FORMATS = ('legacy', 'renamed', 'event_time_utc', 'occurred_at')
EVIDENCE = {}


def events():
    # Numeric row order 2 < 10, equal timestamps, file tie, UTC day boundaries,
    # exactly 30 minutes and 30 minutes + 1 second all have explicit expectations.
    positions = [
        ('2019-Nov.csv.gz', 0, '2019-11-16T23:59:59', 42, 'view'),
        ('2019-Nov.csv.gz', 1, '2019-11-17T00:00:00', 42, 'view'),
        ('2019-Nov.csv.gz', 2, '2019-11-17T00:00:00', 42, 'cart'),
        ('2019-Nov.csv.gz', 10, '2019-11-17T00:00:00', 42, 'view'),
        ('2019-Nov.csv.gz', 11, '2019-11-17T00:30:00', 42, 'view'),
        ('2019-Nov.csv.gz', 12, '2019-11-17T01:00:01', 42, 'purchase'),
        ('Z.csv.gz', 0, '2019-11-17T01:00:01', 77, 'purchase'),
        ('Z.csv.gz', 1, '2019-11-18T00:00:00', 77, 'view'),
    ]
    return [dict(event_id=f'{source}:{row}', source=source, event_seq=row,
                 event_time=datetime.fromisoformat(at).replace(tzinfo=timezone.utc),
                 event_type=kind, product_id=100 + index, user_id=user,
                 category_id=None if index == 2 else 9,
                 category_code=None if index == 2 else 'test.category',
                 brand=None if index == 2 else 'brand',
                 price=0.0 if index == 1 else 12.5, user_session='raw')
            for index, (source, row, at, user, kind) in enumerate(positions)]


def write_parquet(path, rows, generation):
    table = pa.Table.from_pylist(rows)
    if generation != 'legacy':
        names = {'source': 'source_file', 'event_seq': 'source_row'}
        if generation != 'renamed':
            names['event_time'] = generation
        table = table.rename_columns([names.get(name, name) for name in table.column_names])
        # In clean Delta, source denotes provenance, not the original filename.
        table = table.append_column('source', pa.array(['replay'] * len(rows)))
    pq.write_table(table, path)


def replay_values(path):
    return [(row['event_id'], row['event_time'].isoformat(), row['source'], row['event_seq'])
            for row in events_in_order(path)]


class ReplayColumnCompatibilityTests(unittest.TestCase):
    def test_ids_and_numeric_file_row_order_match_all_four_formats(self):
        rows = events()
        expected = [(row['event_id'], row['event_time'].isoformat(), row['source'], row['event_seq'])
                    for row in rows]
        with tempfile.TemporaryDirectory() as temp:
            for generation in FORMATS:
                with self.subTest(generation=generation):
                    path = Path(temp) / f'{generation}.parquet'
                    write_parquet(path, rows, generation)
                    self.assertEqual(replay_values(path), expected)
        EVIDENCE['replay'] = {'formats': list(FORMATS), 'rows_per_format': len(rows),
                              'event_ids': [row['event_id'] for row in rows],
                              'id_and_order_mismatches': 0}

    def test_out_of_order_rows_are_rejected_in_every_format(self):
        rows = events()
        rows[2], rows[3] = rows[3], rows[2]
        with tempfile.TemporaryDirectory() as temp:
            for generation in FORMATS:
                with self.subTest(generation=generation):
                    path = Path(temp) / f'{generation}.parquet'
                    write_parquet(path, rows, generation)
                    with self.assertRaisesRegex(ValueError, 'out of order or repeated at 2019-Nov.csv.gz:2'):
                        replay_values(path)

    def test_repeated_positions_are_rejected_in_every_format(self):
        rows = events()
        rows.insert(3, dict(rows[2]))
        with tempfile.TemporaryDirectory() as temp:
            for generation in FORMATS:
                with self.subTest(generation=generation):
                    path = Path(temp) / f'{generation}.parquet'
                    write_parquet(path, rows, generation)
                    with self.assertRaisesRegex(ValueError, 'out of order or repeated at 2019-Nov.csv.gz:2'):
                        replay_values(path)


@unittest.skipUnless(importlib.util.find_spec('pyspark') and importlib.util.find_spec('soda_core'),
                     'Run daily quality tests in the Spark/Soda image')
class DailyQualityColumnCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import daily_quality_batch as quality
        cls.quality = quality
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name).resolve()
        cls.spark = quality.spark_session(cls.root)
        cls.spark.sparkContext.setLogLevel('ERROR')
        cls.limits = cls.root / 'limits.json'
        cls.limits.write_text(json.dumps({
            **{f'{name}_null_rate': {'max': 0.5, 'severity': 'warning'}
               for name in quality.NULL_FIELDS},
            'zero_price_rate': {'max': 0.5, 'severity': 'warning'},
            'session_p99_seconds': {'max': 7200, 'severity': 'block'},
        }))
        EVIDENCE['spark_version'] = cls.spark.version

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()
        cls.temp.cleanup()

    def run_quality(self, rows, generation, case):
        path = self.root / f'{case}-{generation}.parquet'
        output = self.root / f'{case}-{generation}'
        write_parquet(path, rows, generation)
        argv = ['daily_quality_batch', '--input', str(path), '--day', '2019-11-17',
                '--run-id', 'column-compat', '--limits', str(self.limits), '--output', str(output)]
        # Reuse one real Spark session across CLI invocations. All reading,
        # normalization, filtering, Soda checks and Delta audit writes are real.
        with patch.object(sys, 'argv', argv), patch.object(self.quality, 'spark_session', return_value=self.spark), \
                patch.object(self.spark, 'stop'):
            code = self.quality.main()
        report = json.loads((output / 'verification.json').read_text())
        audit = (self.spark.read.format('delta').load(str(output / 'quality_check_results'))
                 .select('check_id', 'metric_json', 'failure_threshold', 'result', 'severity').collect())
        audit = {row.check_id: {**row.asDict(), 'metric_json': json.loads(row.metric_json)} for row in audit}
        self.assertEqual(set(audit), {row['check_id'] for row in report['check_rows']})
        for row in report['check_rows']:
            saved = audit[row['check_id']]
            self.assertEqual(saved['metric_json'], row['measurement'])
            self.assertEqual(saved['result'], row['result'])
            self.assertEqual(saved['severity'], row['severity'])
            self.assertEqual(saved['failure_threshold'], row['failure_threshold'])
        # Compare IDs at the actual quality input boundary too; Soda's aggregates
        # alone could hide a different selection of events at UTC midnight.
        data = self.quality.legacy_event_columns(self.spark.read.parquet(str(path)))
        selected = (data.where("event_time >= timestamp'2019-11-17 00:00:00' "
                               "AND event_time < timestamp'2019-11-18 00:00:00'")
                    .orderBy('event_time', 'source', 'event_seq').select('event_id').collect())
        self.spark.catalog.clearCache()
        return {'exit_code': code, 'metrics': report['metrics'],
                'checks': sorted(report['check_rows'], key=lambda row: row['check_id']),
                'downstream_allowed': report['downstream_allowed'],
                'selected_event_ids': [row.event_id for row in selected], 'audit_rows': len(audit)}

    def test_normal_day_checks_and_delta_audit_match_all_four_formats(self):
        outputs = {generation: self.run_quality(events(), generation, 'normal') for generation in FORMATS}
        baseline = outputs['legacy']
        self.assertEqual(baseline['exit_code'], 0)
        self.assertTrue(baseline['downstream_allowed'])
        self.assertEqual(baseline['metrics']['event_count'], 6)
        self.assertEqual(baseline['metrics']['session_count'], 3)
        self.assertEqual(baseline['metrics']['session_p99_seconds'], 1800)
        self.assertEqual(baseline['selected_event_ids'], [row['event_id'] for row in events()[1:-1]])
        self.assertEqual(baseline['audit_rows'], 16)  # 10 required + 6 distribution checks.
        self.assertTrue(all(row['result'] == 'pass' for row in baseline['checks']))
        for generation in FORMATS:
            with self.subTest(generation=generation):
                self.assertEqual(outputs[generation], baseline)
        EVIDENCE['normal_quality'] = outputs

    def test_duplicate_and_invalid_source_row_fail_identically(self):
        rows = events()
        rows[3]['event_id'] = rows[2]['event_id']
        rows[4]['event_seq'] = -1
        outputs = {generation: self.run_quality(rows, generation, 'invalid')
                   for generation in ('legacy', 'event_time_utc')}
        baseline = outputs['legacy']
        self.assertEqual(baseline['exit_code'], 1)
        self.assertFalse(baseline['downstream_allowed'])
        failed = {row['check_id'] for row in baseline['checks'] if row['result'] != 'pass'}
        self.assertEqual(failed, {'event_id_unique', 'event_identity_matches_source'})
        self.assertEqual(outputs['event_time_utc'], baseline)
        EVIDENCE['invalid_quality'] = outputs


if __name__ == '__main__':
    result = unittest.main(verbosity=2, exit=False).result
    report = {'tests_run': result.testsRun, 'failures': len(result.failures),
              'errors': len(result.errors), 'skipped': len(result.skipped),
              'passed': result.wasSuccessful() and not result.skipped, **EVIDENCE}
    destination = os.environ.get('COLUMN_COMPAT_OUTPUT')
    if destination:
        Path(destination).mkdir(parents=True, exist_ok=True)
        (Path(destination) / 'verification.json').write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    sys.exit(0 if report['passed'] else 1)
