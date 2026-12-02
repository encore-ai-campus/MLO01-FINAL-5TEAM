"""Exercise recovery from bounded Delta history with the real Kafka request writer."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import redis
from confluent_kafka.admin import NewTopic

from recover_redis import restore
from refined import in_recovery_snapshot
from stream import spark_session
from tool_kafka import create_topics, read_snapshot


def verify(spark, root, run, kafka, redis_url):
    topic = run + '-prediction'
    refined = run + '-refined'
    behavior = run + '-behavior'
    create_topics(kafka, [NewTopic(topic, 2, 1)])
    start = datetime(2019, 11, 17, tzinfo=timezone.utc)
    browser = 'web-' + run
    events = []
    for offset, kind, session, status in (
        (0, 'view', 'first', 'accepted'), (1, 'cart', 'first', 'accepted'),
        (2, 'purchase', 'first', 'accepted'), (3, 'view', 'first', 'accepted'),
        (4, 'view', 'second', 'accepted'), (5, 'view', 'second', 'duplicate'),
        (6, 'view', 'outside', 'accepted'), (7, 'view', 'outside', 'accepted'),
    ):
        at = (start + timedelta(seconds=offset * 1000 + (1800 if offset >= 4 else 0))).isoformat()
        events.append((0, offset, 0, offset, 0, f'web:{run}-{offset}', kind, at, at,
                       offset + 1, 42, browser, 'web', run, f'{run}:{session}', None, status))
    events.append((1, 0, 1, 0, 0, f'web:{run}-late', 'view', start.isoformat(), start.isoformat(),
                   1, 42, browser + '-late', 'web', run, None, None, 'late'))
    schema = ('refined_partition int, refined_offset long, origin_partition int, origin_offset long, '
              'decision_batch long, event_id string, event_type string, event_time string, '
              'replay_time_utc string, sequence long, product_id long, raw_session_id string, '
              'source string, replay_run_id string, session_id string, user_id string, status string')
    spark.createDataFrame(events, schema).write.format('delta').save(str(root / 'refined'))
    checkpoint = root / 'delta-checkpoint'
    (checkpoint / 'commits').mkdir(parents=True)
    (checkpoint / 'offsets').mkdir()
    (checkpoint / 'commits' / '0').write_text('v1\n{}\n')
    (checkpoint / 'offsets' / '0').write_text('v1\n{}\n' + json.dumps({
        behavior: {'0': 8, '1': 1}, refined: {'0': 8, '1': 1}}))
    args = SimpleNamespace(run_id=run, refined_topic=refined, behavior_topic=behavior,
                           boundary='{"0":7,"1":1}', behavior_boundary='{"0":6,"1":1}',
                           batch_history=None, redis_url=redis_url, session_safety_ttl_seconds=300,
                           prediction_topic=topic, prediction_completed_offsets='{"0":1,"1":0}',
                           prediction_input_calculator='libs.features.redis_purchase_inputs:calculate',
                           prediction_input_version='recovery-test', replay_prediction_permille=1000, kafka=kafka)
    for attempt in (1, 2):
        args.recover_redis = root / f'receipt-{attempt}.json'
        restore(spark, args, root)
        receipt = json.loads(args.recover_redis.read_text())
        assert receipt['prediction_requests_republished'] == 2
        assert receipt['behavior_boundary'] == {'0': 6, '1': 1}
        assert in_recovery_snapshot(receipt, 0, 5, 0, 5)
        assert not in_recovery_snapshot(receipt, 0, 6, 0, 6)
        assert not in_recovery_snapshot(receipt, 0, 7, 0, 5)
    rows = [json.loads(record.value()) for record in read_snapshot(kafka, topic, timeout=30)]
    grouped = {}
    for row in rows:
        grouped.setdefault(row['input_event_id'], []).append(row)
    assert len(rows) == 4 and set(grouped) == {f'web:{run}-1', f'web:{run}-4'}, rows
    first, second = (grouped[f'web:{run}-{offset}'] for offset in (1, 4))
    assert first[0]['inputs']['sequence_actions'] == 2
    assert second[0]['inputs']['sequence_actions'] == 1
    for copies in (first, second):
        assert len({(v['session_id'], v['input_event_id'], v['feature_revision']) for v in copies}) == 1
        assert copies[0]['inputs'] == copies[1]['inputs']
    with redis.Redis.from_url(redis_url, decode_responses=True) as client:
        current = client.hgetall('rec:feat:current_session:' + browser)
        late = client.hgetall('rec:feat:current_session:' + browser + '-late')
        assert current['processed_position'] == f'{run}:0:5'
        assert current['feature_revision'] == f'{run}:0:4'
        assert late == {'processed_position': f'{run}:1:0'}
    print('RECOVERY_PREDICTION_VERIFIED ' + json.dumps({
        'run_id': run, 'restores': 2, 'kafka_records': 4, 'unique_request_ids': 2,
        'expected_request_ids_missing': 0, 'stable_request_identity_after_retry': True,
        'closed_session_prefix_actions': first[0]['inputs']['sequence_actions'],
        'post_purchase_requests': 0, 'outside_either_boundary_requests': 0,
        'feature_revision': current['feature_revision'], 'processed_position': current['processed_position'],
        'filtered_only_session_key_restored': True,
    }), flush=True)


if __name__ == '__main__':
    spark = spark_session('verify-prediction-recovery')
    try:
        with TemporaryDirectory() as directory:
            verify(spark, Path(directory), *sys.argv[1:])
    finally:
        spark.stop()
