"""Recheck DATA-10 against saved Delta evidence, using the current feedback schema.

Run with Spark/Delta; --previous points to the extracted vmdone-c08cc9f157
evidence, --team-feedback to the saved team feedback Delta. No live stores change.
"""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from pyspark.sql import functions as F
from delta_contract import FEEDBACK
from prediction_outcomes import build
from stream import spark_session


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--previous', required=True)
    parser.add_argument('--team-feedback', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    previous, output = Path(args.previous), Path(args.output)
    output.mkdir(parents=True, exist_ok=False)
    spark = spark_session('data10-current-delta-contract')
    report = {'complete': False, 'fixture_only': True, 'actual_model_predictions': False}
    try:
        progress = json.loads((previous/'progress.json').read_text(encoding='utf-8'))
        expected = {r['case']: tuple(r['expected']) for r in progress['fixtures']['verified_cases']}
        feedback = spark.read.format('delta').option('versionAsOf', 0).load(str(previous/'fixtures/feedback'))
        # Same 15 cases + identical retransmission; only the input contract changes.
        feedback = (feedback.withColumn('log_id', F.col('prediction_id'))
            .withColumn('request_id', F.lit(None).cast('string'))
            .withColumn('schema_version', F.lit('2')))
        for name, kind in FEEDBACK.items():
            if name not in feedback.columns:
                feedback = feedback.withColumn(name, F.lit(None).cast(kind))
        feedback = feedback.select(*FEEDBACK)
        fixture = output/'current-feedback'
        feedback.write.format('delta').save(str(fixture))
        assert not {'replay_time', 'model_version', 'prediction_probability'} & set(feedback.columns)
        assert feedback.where('request_id IS NOT NULL OR log_id != prediction_id').count() == 0
        output_args = SimpleNamespace(feedback_delta=str(fixture), feedback_version=0,
            sessions=str(previous/'fixtures/sessions'), purchases=str(previous/'fixtures/purchases'),
            session_manifest=str(previous/'fixtures/manifest.json'),
            completion=str(previous/'runtime-outcomes/processing-complete.json'),
            output=str(output/'prediction_outcomes_test'), report=str(output/'first-report.json'),
            partitions=2, time_column='replay_time_utc', fixture_only=True)
        first = build(spark, output_args)
        before = spark.read.format('delta').load(output_args.output).orderBy('prediction_id').collect()
        actual = {r.prediction_id: (r.label, r.status, r.reason) for r in before}
        assert actual == expected, (actual, expected)
        assert len(before) == 15 and all(r.request_id is None for r in before)
        input_values = {r.prediction_id: r for r in feedback.collect()}
        assert all(r.model_version == input_values[r.prediction_id].conversion_model_version and
                   r.prediction_probability == input_values[r.prediction_id].purchase_probability for r in before)
        second = build(spark, output_args)
        after = spark.read.format('delta').load(output_args.output).orderBy('prediction_id').collect()
        assert before == after and len(after) == 15
        spark.createDataFrame(after, spark.read.format('delta').load(output_args.output).schema).coalesce(1).write.parquet(
            str(output/'prediction-outcomes-export'))
        (output/'input-schema.json').write_text(feedback.schema.json(), encoding='utf-8')
        (output/'case-results.json').write_text(json.dumps([dict(case=k, expected=v, actual=actual[k], passed=True)
            for k, v in expected.items()], ensure_ascii=False, indent=2), encoding='utf-8')

        # Replay the four stored team test predictions without manufacturing IDs or requests.
        team = spark.read.format('delta').option('versionAsOf', 1).load(args.team_feedback)
        team_predictions = team.where("log_type = 'prediction'")
        team_predictions.coalesce(1).write.parquet(str(output/'team-stored-predictions'))
        assert team_predictions.count() == 4
        output_args.feedback_delta = args.team_feedback
        output_args.feedback_version = 1
        output_args.sessions = str(previous/'runtime-outcomes/sessions')
        output_args.purchases = str(previous/'runtime-outcomes/purchases')
        output_args.session_manifest = str(previous/'runtime-outcomes/manifest.json')
        output_args.output = str(output/'team-stored-labels')
        output_args.report = str(output/'team-report.json')
        team_report = build(spark, output_args)
        team_rows = spark.read.format('delta').load(output_args.output).collect()
        prior = spark.read.format('delta').load(str(previous/'existing-feedback-labels')).collect()
        assert {(r.replay_run_id, r.prediction_id, r.label, r.status, r.reason) for r in team_rows} == {
            (r.replay_run_id, r.prediction_id, r.label, r.status, r.reason) for r in prior}
        report.update(complete=True, physical_input_rows=feedback.count(), unique_predictions=15,
            verified_cases=15, rows_after_reexecution=len(after), reexecution_identical=True,
            request_id_null=True, log_id_equals_prediction_id=True, output_values_match_input=True,
            input_columns=list(FEEDBACK), first_run=first, second_run=second,
            team_stored_predictions=team_report['rows_processed'], team_labels_unchanged=True,
            team_historical_id_rule=True,
            team_note='Previously stored VM test feedback; not new live API/model requests',
            join_identity=['replay_run_id', 'prediction_id'], visit_join=['replay_run_id', 'session_id'])
    finally:
        (output/'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        spark.stop()


if __name__ == '__main__':
    main()
