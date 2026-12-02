"""Reproduce PR #136's recovery, replay-reset and renamed-input review findings."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as Row

from pyspark.sql import functions as F

from event_schema import legacy_event_columns
from online_features.daily_interest import publish
from recover_redis import restore
from redis import Redis
from refined import REDIS_APPLY, action_table, apply_redis_pipeline, record_session_positions, rejection_reason
from reco.replay_parquet import ReplayClock, events_in_order
from reco.replay_status import RedisReplayStatus
from stream import spark_session


def snapshot(client):
    result = {}
    for key in sorted(client.scan_iter()):
        if not key.startswith(('rec:feat:', 'data06:')):
            continue
        kind = client.type(key)
        if kind == 'hash':
            value = client.hgetall(key)
            for field in ('features', 'items', 'last_positions', 'state'):
                if field in value:
                    value[field] = json.loads(value[field])
        elif kind == 'list':
            value = client.lrange(key, 0, -1)
        else:
            value = client.get(key)
            try:
                value = json.loads(value)
            except ValueError:
                pass
        result[key] = value
    return result


def main():
    root = Path('/results')
    run = 'pr136-recovery'
    local = root / 'checkpoint' / run
    local.mkdir(parents=True)
    os.environ['DATA06_ACTION_DELTA_URI'] = (root / 'object-tables').as_uri()
    spark = spark_session('pr136-review-recovery')
    spark.sparkContext.setLogLevel('ERROR')
    try:
        events = []
        for offset, kind, product in ((0, 'view', 100), (1, 'view', 100), (2, 'purchase', 100), (3, 'view', 101)):
            at = f'2019-11-17T00:00:0{offset}Z'
            events.append(dict(run_id=run, event_id=f'2019-Nov.csv.gz:{offset}', event_type=kind,
                               event_time=at, replay_time_utc=at, user_id='42', product_id=product,
                               source='replay', source_file='2019-Nov.csv.gz', source_row=offset,
                               event_seq=offset, sequence=offset, session_id='2019-Nov.csv.gz:0',
                               origin_partition=0, origin_offset=offset, refined_partition=0,
                               refined_offset=offset, decision_batch=0, status='accepted'))
        frame = spark.createDataFrame(events)
        remote = action_table(local, 'refined')
        frame.write.format('delta').save(str(remote))
        assert not (local / 'refined').exists()
        cp = local / 'delta-checkpoint'
        (cp / 'commits').mkdir(parents=True)
        (cp / 'offsets').mkdir()
        (cp / 'commits' / '0').write_text('v1\n{}\n')
        (cp / 'offsets' / '0').write_text('v1\n{}\n' + json.dumps({'clean': {'0': 4}}))
        args = Row(run_id=run, refined_topic='clean', boundary='{"0":4}', behavior_boundary=None,
                   batch_history=None, redis_url='redis://pr136-review-redis:6379/0',
                   session_safety_ttl_seconds=300, prediction_topic=None)
        with Redis.from_url(args.redis_url, decode_responses=True) as client:
            assert client.dbsize() == 0
            client.hset(f'rec:clock:{run}', 'replay_time_utc', '2019-11-17T00:00:04Z')
            apply = client.register_script(REDIS_APPLY)
            requests = Row(ttl=300, publish=lambda *args: False)
            rows = [Row(**event) for event in events]
            assert apply_redis_pipeline(client, apply, run, rows, lambda *args: None, requests=requests) == (4, 0)
            record_session_positions(client, run, rows, 300)
            expected = snapshot(client)
            for attempt in (1, 2):
                for key in list(client.scan_iter()):
                    if key.startswith(('rec:feat:', 'data06:')):
                        client.delete(key)
                args.recover_redis = root / f'receipt-{attempt}.json'
                restore(spark, args, local)
                actual = snapshot(client)
                assert actual == expected, {'missing': sorted(set(expected) - set(actual)),
                                             'differing': [key for key in expected if expected[key] != actual.get(key)]}
            assert client.lrange('rec:feat:session:2019-Nov.csv.gz:0:recent', 0, -1) == ['101', '100']
            assert json.loads(client.hget('rec:feat:user:42:purchased', 'items'))['100']
            day = json.loads(client.hget('rec:feat:user:42:interest_day:2019-11-17', 'state'))
            assert day['products']['100']['2019-Nov.csv.gz:0']['views'] == 2

            # Replay the same day under a fresh run after clearing all old publication pointers.
            client.hset('rec:clock:current', mapping={'last_run_id': run, 'replay_run_id': run})
            cutoff = datetime(2019, 11, 17, tzinfo=timezone.utc)
            assert publish(client, [], cutoff=cutoff, definition_version='review', run_id=run)
            status = RedisReplayStatus(client, 'fresh-review', lambda: {}, interval=60)
            clock = ReplayClock(cutoff.timestamp(), 10)
            status.start(clock)
            status.finished.set()
            status.thread.join()
            status.lock.release()
            assert not client.exists('rec:feat:interest:vreview', 'rec:feat:interest:vreview:previous')
            assert publish(client, [], cutoff=cutoff, definition_version='review', run_id='fresh-review')

        import pyarrow as pa
        import pyarrow.parquet as pq
        renamed = root / 'renamed.parquet'
        legacy = root / 'legacy.parquet'
        old = [dict(event_id=f'oct.csv.gz:{i}', event_time=datetime(2019, 10, 1, 0, 0, i, tzinfo=timezone.utc),
                    source='oct.csv.gz', event_seq=i) for i in range(2)]
        new = [{**{k: v for k, v in row.items() if k not in ('source', 'event_seq')},
                'source_file': row['source'], 'source_row': row['event_seq']} for row in old]
        pq.write_table(pa.Table.from_pylist(old), legacy)
        pq.write_table(pa.Table.from_pylist(new), renamed)
        assert list(events_in_order(legacy)) == [{k: v for k, v in row.items()
                                                  if k not in ('source_file', 'source_row')}
                                                 for row in events_in_order(renamed)]
        modern = (frame.withColumn('event_time_utc', F.to_timestamp('event_time')).drop('event_time')
                  .withColumn('source', F.lit('replay')))
        (modern.withColumn('category_id', F.lit(9)).withColumn('category_code', F.lit('test'))
         .withColumn('brand', F.lit('test')).withColumn('price', F.lit(10.0))
         .write.format('delta').save(str(root / 'quality-input')))
        normalized = legacy_event_columns(modern)
        assert normalized.select('event_time', 'source', 'event_seq').collect() == (
            legacy_event_columns(frame.withColumn('event_time', F.to_timestamp('event_time')))
            .select('event_time', 'source', 'event_seq').collect())
        assert normalized.where(F.col('event_time') >= F.lit('2019-11-17').cast('timestamp')).count() == 4
        bad = dict(events[0], replay_time_utc='broken')
        assert rejection_reason(bad, 1573948800000, '42', run) == 'invalid_event_time'
        report = {'recovered_keys': len(expected), 'restores': 2, 'mismatched_keys': 0,
                  'recent_views': ['101', '100'], 'purchased_item': '100', 'repeat_view_count': 2,
                  'table_uri': str(remote), 'local_refined_absent': True,
                  'same_day_new_run_publication': True, 'old_new_parquet_identical': True,
                  'new_delta_normalized_rows': 4, 'malformed_replay_clock_rejected': True,
                  'object_backend': 'file URI through action_table; team S3 remains to verify'}
        (root / 'verification.json').write_text(json.dumps(report, indent=2))
        print('PR136_REVIEW_RESULT ' + json.dumps(report), flush=True)
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
