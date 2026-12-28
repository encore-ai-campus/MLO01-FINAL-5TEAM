"""Verify glossary 9.6 writes, typed columns, incremental history and retries."""
import json
import os
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from delta_contract import ACTION, FEEDBACK, JUDGE, batch_replay_time
from feedback import write_feedback
from refined import decision_message, write_action_contract
from stream import spark_session


def main():
    spark = spark_session('verify-delta-contract')
    args = SimpleNamespace(run_id='fixture96', judge_run_id='fixture96-judge',
                           feature_version='96-test', feature_dwell_cap_ms=5_000,
                           feature_price_bands={'9': [10, 20, 30, 40]})
    start = datetime(2019, 11, 1, tzinfo=timezone.utc)
    def action(index, event_type, seconds, product='77'):
        return {'schema_version': '1', 'source': 'replay', 'replay_run_id': args.run_id,
                'event_id': f'oct.csv.gz:{index}', 'source_file': 'oct.csv.gz', 'source_row': index,
                'event_time_utc': (start + timedelta(seconds=seconds)).isoformat(),
                'replay_time_utc': (start + timedelta(seconds=seconds)).isoformat(),
                'produced_at_utc': '2026-11-27T00:00:00Z', 'event_type': event_type,
                'product_id': product, 'user_id': '2053013555631882655',
                'category_id': '9', 'price': 22.0, 'sequence': index}

    def frame(records):
        return spark.createDataFrame(records, 'partition int, offset long, value string')

    def events(batch, records):
        judged_at = batch_replay_time((event, status) for _, event, status in records)
        assert judged_at == batch_replay_time((event, status) for _, event, status in reversed(records))
        output = []
        for offset, event, status in records:
            row = SimpleNamespace(partition=0, offset=offset, broker_ms=0, key=event['user_id'])
            _, value, _, _ = decision_message(args, batch, row, event, status, None,
                                               'oct.csv.gz:0' if status == 'accepted' else None, judged_at)
            output.append((0, offset + 100, value))
        return frame([(0, offset, json.dumps(event)) for offset, event, _ in records]), frame(output)

    def feedback(index, kind):
        value = {'schema_version': '1', 'log_id': f'log-{index}', 'log_type': kind, 'source': 'web',
                'raw_session_id': 'web-test', 'replay_run_id': args.run_id, 'event_time_utc': start.isoformat(),
                'replay_time_utc': start.isoformat(), 'produced_at_utc': start.isoformat(),
                'product_id': '2053013555631882655' if kind != 'prediction' else None}
        if kind == 'prediction':
            value.update(prediction_id=value['log_id'], request_id=None,
                         purchase_probability=.42, conversion_model_version='fixture', status='ok',
                         inputs={'sequence_actions': 1, 'last_pair': 'start'})
        return value

    try:
        with (nullcontext(os.environ['VERIFY_DELTA_OUTPUT']) if os.getenv('VERIFY_DELTA_OUTPUT')
              else TemporaryDirectory()) as temp:
            root = Path(temp) / args.run_id
            root.mkdir()
            first = events(0, [(0, action(0, 'view', 1), 'accepted')])
            second = events(1, [(1, action(1, 'cart', 9), 'accepted'),
                                (2, action(2, 'view', 10), 'accepted'),
                                (3, action(2, 'view', 10), 'duplicate'),
                                (4, action(4, 'view', 5), 'late'),
                                (5, action(5, 'view', 99999), 'invalid')])
            write_action_contract(*first, root, args)
            write_action_contract(*second, root, args)
            write_action_contract(*second, root, args)
            feedback_input = frame([(0, i, json.dumps(feedback(i, kind))) for i, kind in
                                    enumerate(('impression', 'click', 'prediction'))]
                                   + [(0, 3, json.dumps(feedback(1, 'click')))])
            write_feedback(feedback_input, root / 'bronze_feedback')

            def read(table):
                return spark.read.format('delta').load(str(root / table))

            raw, clean, history, feedback_table = [read(name) for name in (
                'bronze_behavior', 'silver_behavior', 'gold_session_feature', 'bronze_feedback')]
            assert (root / 'silver_behavior').is_dir() and not (root / 'behavior_clean').exists()
            from delta.tables import DeltaTable
            audit_versions = {'silver_behavior': int(DeltaTable.forPath(spark, str(root / 'silver_behavior')).history(1).first().version)}
            assert set(raw.columns) == set(ACTION) | {'behavior_partition', 'behavior_offset', 'ingested_at_utc'}
            assert set(clean.columns) == set(ACTION) | set(JUDGE) | {
                'clean_partition', 'clean_offset', 'ingested_at_utc'}
            assert set(feedback_table.columns) == set(FEEDBACK) | {
                'feedback_partition', 'feedback_offset', 'ingested_at_utc'}
            assert raw.count() == clean.count() == 6 and feedback_table.count() == 3
            assert 'available_at' not in history.columns
            assert raw.first().user_id == '2053013555631882655'
            assert feedback_table.where("log_id = 'log-1'").first().feedback_offset == 1
            predicted = feedback_table.where("log_type = 'prediction'").selectExpr(
                'purchase_probability', 'conversion_model_version', 'to_json(inputs) AS inputs').first()
            assert predicted.purchase_probability == .42 and predicted.conversion_model_version == 'fixture'
            assert json.loads(predicted.inputs) == {'sequence_actions': 1, 'last_pair': 'start'}
            judged = clean.orderBy('behavior_offset').collect()
            assert [row.judge_result for row in judged] == ['passed', 'passed', 'passed', 'duplicate', 'late', 'schema_error']
            assert [row.judge_batch_number for row in judged] == [0, 1, 1, 1, 1, 1]
            assert all(row.judge_run_id == args.judge_run_id and row.clean_offset == row.behavior_offset + 100
                       for row in judged)
            assert len({row.judged_replay_time_utc for row in judged[1:]}) == 1
            assert judged[-1].judged_replay_time_utc.second == 10
            snapshots = history.orderBy('behavior_offset').collect()
            assert [row.behavior_offset for row in snapshots] == [0, 1, 2]
            assert snapshots[0].recent_products[0].dwell_ms is None
            assert snapshots[1].recent_products[0].dwell_ms == 5000
            last = snapshots[-1]
            assert last.feature_revision == 'fixture96:0:2' and last.feature_version == args.feature_version
            assert (last.view_count, last.cart_count, last.repeat_view_count, last.category_count) == (2, 1, 1, 1)
            assert last.elapsed_ms == 9000 and last.dwell_sum_ms == 5000 and last.dwell_count == 1
            assert last.price_bands[0].band == 3 and last.seen_product_ids == ['77']
            assert [row.event_type for row in last.recent_actions] == ['view', 'cart', 'view']
            assert last.recent_products[0].dwell_ms is None and last.last_event_type == 'view'
            live_root = root.parent / 'fixture-live'
            live_root.mkdir()
            live_args = SimpleNamespace(**vars(args))
            live_args.live_action_clock = True
            live_event = {**action(7, 'view', 20), 'source': 'web',
                          'replay_run_id': None, 'source_file': None, 'source_row': None}
            live_input = events(2, [(7, live_event, 'accepted')])
            write_action_contract(*live_input, live_root, live_args)
            write_action_contract(*live_input, live_root, live_args)
            for table in ('bronze_behavior_live', 'silver_behavior_live'):
                live_rows = spark.read.format('delta').load(str(live_root / table)).collect()
                assert len(live_rows) == 1
                assert live_rows[0].source == 'web' and live_rows[0].replay_run_id is None
            assert not (live_root / 'bronze_behavior').exists() and not (live_root / 'silver_behavior').exists()
        print('DELTA_96_VERIFIED ' + json.dumps({
            'bronze_behavior': 6, 'silver_behavior': 6, 'gold_session_feature': 3, 'bronze_feedback': 3,
            'action_batch_retry_extra_rows': 0, 'feedback_duplicate_extra_rows': 0,
            'deterministic_judge_fields': True, 'incremental_feature_state': True,
            'live_bronze_rows': 1, 'live_silver_rows': 1, 'live_retry_extra_rows': 0,
            'delta_versions': audit_versions,
            'folder_matches_audit_table': True,
        }), flush=True)
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
