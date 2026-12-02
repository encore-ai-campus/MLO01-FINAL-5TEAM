"""Exercise the four #194 contract updates with Kafka, Spark and Delta."""
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from delta_contract import feedback_rows
from feedback import write_feedback
from refined import parsed_actions, rejection_reason
from recent_actions import ConversionRequests, advance_actions
from stream import spark_session
from tool_kafka import create_topics, read_snapshot
from confluent_kafka.admin import NewTopic
from fallback_popularity import build, stage
from publish_fallback_popularity import verify_list, publish, digest
from verify_fallback_publication import verify as verify_publication
import boto3
from botocore.config import Config


def main():
    root = Path('/results')
    run = 'wire-v2-' + uuid4().hex[:8]
    spark = spark_session('wire-v2-contract')
    spark.sparkContext.setLogLevel('ERROR')
    report = {'run_id': run, 'remaining': ['team web/API integration', 'full replay latency measurement']}
    try:
        browser = 'web-' + str(uuid4())
        at = '2019-11-01T00:00:00.000Z'
        event = dict(schema_version='2', source='web', replay_run_id=run, event_id='web:' + str(uuid4()),
                     raw_session_id=browser, sequence=1, user_id='web-17', product_id='100',
                     category_id='2053013555631882655', category_code='electronics', brand='test', price=0.0,
                     occurred_at=at, replay_clock_at=at, produced_at='2026-12-01T00:00:00.000Z',
                     source_file=None, source_row=None, event_type='view')
        wire = spark.createDataFrame([(browser, json.dumps(event))], 'key string, value string')
        parsed = parsed_actions(wire, include_web=True).first()
        parsed_event = parsed.event.asDict()
        assert rejection_reason(parsed_event, parsed.event_ms, browser, run, wire_fields=set(event)) is None
        for field in ('occurred_at', 'replay_clock_at', 'produced_at'):
            bad = dict(parsed_event)
            bad.pop(field)
            assert rejection_reason(bad, parsed.event_ms, browser, run, wire_fields=set(event)-{field})
        old = {**event, 'schema_version': '1'}
        for new, previous in (('occurred_at', 'event_time_utc'), ('replay_clock_at', 'replay_time_utc'),
                              ('produced_at', 'produced_at_utc')):
            old[previous] = old.pop(new)
        legacy = parsed_actions(spark.createDataFrame([(browser, json.dumps(old))],
                                                      'key string, value string'), include_web=True).first()
        assert rejection_reason(legacy.event.asDict(), legacy.event_ms, browser, run, wire_fields=set(old)) is None
        report['actions'] = {'v2_accepted': True, 'v1_accepted': True, 'missing_v2_time_fields_rejected': 3}
        from delta_contract import behavior_rows
        stored = behavior_rows(spark.createDataFrame([(0, 0, json.dumps(event))],
                                                     'partition int, offset long, value string'), run).first()
        assert stored.event_time_utc is not None and stored.replay_time_utc is not None
        assert stored.produced_at_utc is not None and stored.category_id == event['category_id']
        report['actions']['delta_common_times_preserved'] = True

        topic = run + '-prediction'
        create_topics('kafka:9092', [NewTopic(topic, 2, 1, config={'message.timestamp.type': 'LogAppendTime'})])
        args = SimpleNamespace(prediction_input_calculator='libs.features.redis_purchase_inputs:calculate',
                               kafka='kafka:9092', prediction_topic=topic, prediction_input_version='v2-test',
                               replay_prediction_permille=1000, session_safety_ttl_seconds=300)
        sender = ConversionRequests(args)
        action = advance_actions([], event_id=event['event_id'], product_id=100, event_type='view',
                                 sequence=1, event_time=at)
        internal = SimpleNamespace(**parsed_event, origin_partition=0, origin_offset=0)
        assert sender.publish(run, internal, event['event_id'], action)
        assert sender.publish(run, internal, event['event_id'], action)
        messages = [json.loads(m.value()) for m in read_snapshot('kafka:9092', topic, timeout=15)]
        assert len(messages) == 2
        for message in messages:
            assert message['schema_version'] == '2'
            assert all(message[k] for k in ('occurred_at', 'replay_clock_at', 'produced_at', 'input_occurred_at'))
            assert message['occurred_at'] == message['input_occurred_at'] == at
            assert not {'event_time_utc', 'replay_time_utc', 'produced_at_utc', 'input_time_utc'} & message.keys()
        report['prediction'] = {'kafka_records': 2, 'distinct_request_identity': len({
            (m['source'], m['replay_run_id'], m['event_id']) for m in messages}), 'schema_version': '2'}

        logs = []
        for index, kind in enumerate(('impression', 'click', 'prediction')):
            logs.append(dict(schema_version='2', source='web', replay_run_id=run, log_id=f'{run}-{index}',
                             log_type=kind, raw_session_id=browser, occurred_at=at, replay_clock_at=at,
                             produced_at=event['produced_at'], feature_as_of_at=at, input_occurred_at=at,
                             impression_id=f'{run}-0', product_id='2053013555631882655',
                             session_id=event['event_id']))
        frame = spark.createDataFrame([(0, i, json.dumps(log)) for i, log in enumerate(logs)],
                                      'partition int, offset long, value string')
        path = root / 'feedback'
        write_feedback(frame, path)
        write_feedback(frame, path)
        rows = spark.read.format('delta').load(str(path)).collect()
        assert len(rows) == 3
        for row in rows:
            assert row.event_time_utc is not None and row.replay_time_utc is not None and row.produced_at_utc is not None
            assert row.feature_as_of_utc is not None and row.input_time_utc is not None
            assert row.product_id == '2053013555631882655'
        report['feedback'] = {'delta_rows': 3, 'retries_extra_rows': 0, 'null_common_timestamps': 0,
                              'large_product_id_preserved': True}

        schema = ('event_time timestamp, event_type string, product_id long, user_id long, category_code string, '
                  'category_id long, brand string, price double, source string, event_seq long')
        def row(day, kind, product, user, price, seq):
            return (datetime.fromisoformat(day), kind, product, user, 'electronics',
                    2053013555631882655, 'brand-' + str(seq), price, 'oct.csv.gz', seq)
        oct_rows = [row('2019-10-30T00:00:00', 'purchase', 100, 1, 10., 0),
                    row('2019-10-30T00:00:01', 'purchase', 100, 2, 10., 1),
                    row('2019-10-30T00:00:02', 'purchase', 101, 3, 20., 2),
                    row('2019-10-31T23:59:59', 'view', 100, 4, 0., 3),
                    row('2019-11-01T00:00:00', 'view', 100, 4, 999., 4)]
        october = root / 'october.parquet'
        spark.createDataFrame(oct_rows, schema).write.parquet(str(october))
        nov_rows = [row('2019-11-01T12:00:00', 'purchase', 102, 5, 30., 5),
                    row('2019-11-01T12:00:00', 'purchase', 102, 5, 40., 6)]
        delta = root / 'refined'
        from pyspark.sql import functions as F
        (spark.createDataFrame(nov_rows, schema)
         .withColumn('source_file', F.col('source')).withColumn('source_row', F.col('event_seq'))
         .withColumn('source', F.lit('replay')).withColumn('event_time_utc', F.col('event_time'))
         .drop('event_seq', 'event_time').withColumn('judge_result', F.lit('passed'))
         .write.format('delta').save(str(delta)))
        for day, directory, revision in ((1, '2019-11-01', 1), (2, '2019-11-02', 1),
                                         (3, '2019-11-03', 1), (2, 'revision-02', 2)):
            cutoff = datetime(2019, 11, day, tzinfo=timezone.utc)
            opts = dict(refined=delta, delta_version=0, replay_run_id=run) if day > 1 else {}
            doc = build(spark, cutoff=cutoff, processed_through=cutoff, october=october,
                        revision=revision, **opts)
            assert doc['format_version'] == 2
            assert [p['product_id'] for p in doc['overall']] == (['100', '101'] if day == 1 else ['100', '101', '102'])
            if day == 1:
                assert doc['overall'][0]['price'] == 0 and doc['overall'][0]['brand'] == 'brand-3'
            else:
                assert doc['overall'][2]['price'] == 40 and doc['overall'][2]['brand'] == 'brand-6'
            folder = root / directory
            folder.mkdir()
            stage(doc, folder / 'popular.json')
            verify_list((folder / 'popular.json').read_bytes())
            for field in ('category_id', 'category_code', 'brand', 'price'):
                broken = json.loads((folder / 'popular.json').read_bytes())
                del broken['overall'][0][field]
                try:
                    verify_list(json.dumps(broken).encode())
                except ValueError:
                    pass
                else:
                    raise AssertionError('Missing product metadata was accepted')
        report['fallback'] = {'lists': 4, 'rank_mismatches': 0, 'cutoff_future_price_excluded': True,
                              'zero_price_preserved': True, 'large_category_id_preserved': True}
        fixed = dict(cutoff=datetime(2019, 11, 2, tzinfo=timezone.utc),
                     processed_through=datetime(2019, 11, 2, tzinfo=timezone.utc),
                     october=october, refined=delta, delta_version=0, replay_run_id=run,
                     generated_at=datetime(2026, 12, 1, tzinfo=timezone.utc), revision=3)
        from fallback_popularity import json_bytes
        assert json_bytes(build(spark, **fixed)) == json_bytes(build(spark, **fixed))
        report['fallback']['same_timestamp_rebuild_bytes_identical'] = True
        s3 = boto3.client('s3', endpoint_url='http://wire-v2-s3:9090', region_name='us-east-1',
                          aws_access_key_id='test', aws_secret_access_key='test',
                          config=Config(retries={'total_max_attempts': 1}, s3={'addressing_style': 'path'}))
        s3.create_bucket(Bucket=run)
        report['publication'] = verify_publication(s3, run, SimpleNamespace(input=root))
        base = json.loads((root / '2019-11-01/popular.json').read_bytes())
        old_base = dict(base, format_version=1)
        old_base['data_cutoff_utc'] = old_base.pop('data_cutoff_at')
        old_base['generated_at_utc'] = old_base.pop('generated_at')
        for ranks in (old_base['overall'], *old_base['by_category'].values()):
            for item in ranks:
                for key in ('category_id', 'category_code', 'brand', 'price'):
                    item.pop(key)
        migration_bucket = run + '-migration'
        s3.create_bucket(Bucket=migration_bucket)
        old_key = f"fallback/base/{base['list_version']}/popular.json"
        old_body = json.dumps(old_base).encode()
        s3.put_object(Bucket=migration_bucket, Key=old_key, Body=old_body)
        s3.put_object(Bucket=migration_bucket, Key='fallback/base/manifest.json', Body=json.dumps({
            'replay_run_id': 'base', 'versions': [{'list_version': base['list_version'],
            'data_cutoff_utc': base['data_cutoff_at'], 'key': old_key, 'sha256': digest(old_body)}]}).encode())
        body = (root / '2019-11-01/popular.json').read_bytes()
        try:
            publish(s3, migration_bucket, body, digest(body).encode())
        except ValueError as error:
            assert '--revision 2' in str(error)
        else:
            raise AssertionError('A format 1 base was silently retained')
        base2 = build(spark, cutoff=datetime(2019, 11, 1, tzinfo=timezone.utc),
                      processed_through=datetime(2019, 11, 1, tzinfo=timezone.utc),
                      october=october, revision=2)
        from fallback_popularity import json_bytes
        migrated = json_bytes(base2)
        assert publish(s3, migration_bucket, migrated, digest(migrated).encode()) == 'published'
        assert publish(s3, migration_bucket, migrated, digest(migrated).encode()) == 'already_published'
        report['migration'] = {'legacy_manifest_read': True, 'legacy_base_skip_blocked': True,
                               'v2_base_revision': 2, 'retry_idempotent': True}
        (root / 'verification.json').write_text(json.dumps(report, indent=2))
        print('WIRE_V2_RESULT ' + json.dumps(report), flush=True)
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
