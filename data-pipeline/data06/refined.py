"""Local split streaming workers. Each stage has its own Spark checkpoint."""
import argparse
import hashlib
import json
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_EXCEPTION
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from time import perf_counter, time

import event_schema as fields
from pyspark.sql import Window, functions as F
from pyspark.sql.types import LongType, StringType, StructField, StructType

from stream import EVENT_FIELDS, EVENT_SCHEMA, KAFKA_JSON_TYPES, spark_session
from delta_contract import RESULT, batch_replay_time, behavior_rows
from feature_history import write_history
from session_feature_tables import GOLD_TABLE, ensure_gold_ready
from delta_paths import action_table
from online_features.interest import PREPARE_INTEREST, WRITE_INTEREST
from redis_connection import connect_redis
from redis_contract import parse_time, user_key, utc_string
from user_state_storage import dump_user_state, load_user_state
from recent_actions import ACTION_TYPES, ConversionRequests, actions_from_history, apply_list_event, session_keys, session_events, serving_requests
from replay_policy import DEFAULT_RETENTION_SECONDS, kafka_read_options, validate_replay_speed
from checkpoint_paths import selected_checkpoint


def now_ms():
    return int(time() * 1000)


def configured_start_offsets(topics, starting_offsets):
    """Pin only a fresh source; an explicit recovery offset always takes priority."""
    raw = os.getenv('DATA06_STARTING_OFFSETS_JSON')
    if starting_offsets != 'earliest' or not raw:
        return starting_offsets
    mapping = json.loads(raw)
    names = [name.strip() for name in topics.split(',') if name.strip()]
    if not isinstance(mapping, dict) or not names:
        raise ValueError('Pinned Kafka start offsets must be a topic map')
    result = {}
    for name in names:
        offsets = mapping.get(name)
        if not isinstance(offsets, dict) or not offsets or any(
                not isinstance(partition, str) or not partition.isdecimal()
                or type(offset) is not int or offset < 0
                for partition, offset in offsets.items()):
            raise ValueError('Missing or invalid pinned Kafka offsets for ' + name)
        result[name] = offsets
    return json.dumps(result, sort_keys=True)


def kafka_stream(spark, args, topics, starting_offsets='earliest', *, max_offsets=None, live_decision=False):
    return (spark.readStream.format('kafka')
            .option('kafka.bootstrap.servers', args.kafka).option('subscribe', topics)
            .option('startingOffsets', configured_start_offsets(topics, starting_offsets)).option('maxOffsetsPerTrigger',
                args.batch_size if max_offsets is None else max_offsets)
            .options(**kafka_read_options(live_decision=live_decision)).load()
            .select('topic', 'partition', 'offset', F.unix_millis('timestamp').alias('broker_ms'),
                    F.col('key').cast('string').alias('key'), F.col('value').cast('string').alias('value')))


def run_query(frame, checkpoint, callback, args):
    writer = frame.writeStream.option('checkpointLocation', str(checkpoint)).foreachBatch(callback)
    if args.continuous:
        writer = writer.trigger(processingTime=args.trigger)
    else:
        writer = writer.trigger(availableNow=True)
    stop_signal = getattr(args, 'stop_signal', None)
    if stop_signal is not None and stop_signal.is_set():
        return
    query = writer.start()
    if not args.benchmark_progress and stop_signal is None:
        query.awaitTermination()
        return
    last_batch = -1
    try:
        while stop_signal is None or not stop_signal.is_set():
            terminated = query.awaitTermination(0.25)
            if args.benchmark_progress:
                for batch in query.recentProgress:
                    batch_id = batch['batchId']
                    if batch_id <= last_batch or not batch['numInputRows']:
                        continue
                    started_ms = int(datetime.fromisoformat(
                        batch['timestamp'].replace('Z', '+00:00')).timestamp() * 1000)
                    duration_ms = batch['durationMs']['triggerExecution']
                    version = {
                        'stage': args.stage, 'batch': batch_id, 'committed_ms': started_ms + duration_ms,
                        'end_offsets': batch['sources'][0]['endOffset'], 'trigger_ms': duration_ms,
                        'durations_ms': batch['durationMs'],
                    }
                    print('DATA07_SPLIT ' + json.dumps(version), flush=True)
                    if getattr(args, 'profile_decision_state', False):
                        print('DATA07_STATE ' + json.dumps({'batch': batch_id, 'operators': batch['stateOperators']}),
                              flush=True)
                    last_batch = batch_id
            if terminated:
                break
    finally:
        if query.isActive:
            query.stop()


DECISION_POLICY = 'partition-event-time-quarantine-v1'
INVALID = 'invalid'
ACTION_MESSAGE_FIELDS = {
    'raw_session_id': StringType(), 'replay_run_id': StringType(), 'sequence': LongType(),
    'event_time_utc': StringType(), 'replay_time_utc': StringType(),
    'source_file': StringType(), 'source_row': LongType(),
    'schema_version': StringType(), 'produced_at_utc': StringType(),
    'occurred_at': StringType(), 'replay_clock_at': StringType(), 'produced_at': StringType(),
}
INTERACTIVE_SOURCES = ('web', 'loadtest')
UUID_PATTERN = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', re.IGNORECASE)
INTERACTIVE_REQUIRED = frozenset(('schema_version', 'source', 'replay_run_id', 'event_id', 'raw_session_id',
                                  'event_time_utc', 'replay_time_utc', 'produced_at_utc', 'sequence',
                                  'user_id', 'product_id', 'category_id', 'price', 'event_type'))


def action_source(event):
    source = event.get('source')
    return source if source in INTERACTIVE_SOURCES else 'replay'


def valid_uuid(value):
    return bool(UUID_PATTERN.fullmatch(value)) and bool(value.replace('-', '').strip('0'))


def action_time_valid(value):
    try:
        return parse_time(value).utcoffset() == timedelta(0)
    except (AttributeError, ValueError):
        return False


def decision_group(event, key, run_id):
    source = action_source(event)
    if source in INTERACTIVE_SOURCES:
        return source, event.get('replay_run_id'), event['raw_session_id']
    # Replay keys use user_id. The source data's session value can be shared by users.
    return source, event.get('replay_run_id') or run_id, key


def replay_position(event):
    return (event.get('source_file') or event.get(fields.SOURCE_FILE),
            event.get('source_row') if event.get('source_row') is not None else event.get(fields.SOURCE_ROW))


def decision_order(event, event_ms, partition, offset):
    if action_source(event) in INTERACTIVE_SOURCES:
        return event_ms, '', event['sequence'], partition, offset
    source_file, source_row = replay_position(event)
    return event_ms, source_file, source_row, partition, offset


def decision_state(path, contract):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS contract (id INTEGER PRIMARY KEY CHECK (id = 1), value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS completed (batch INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS partition_clock (partition INTEGER PRIMARY KEY, last_event_ms INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS seen (event_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY, event_ms INTEGER, source TEXT, seq INTEGER
        );
    """)
    with db:
        db.execute('INSERT OR IGNORE INTO contract VALUES (1, ?)', (contract,))
        if db.execute('SELECT value FROM contract WHERE id = 1').fetchone()[0] != contract:
            raise ValueError('Decision input, output, lateness and policy must stay fixed within one replay; '
                             'use a new run and new topics to apply a changed decision policy')
    return db


def classify(db, event, event_ms, prior_max, allowed_lateness_ms):
    event_id = event[fields.EVENT_ID]
    digest = hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()
    known = db.execute('SELECT payload_hash FROM seen WHERE event_id = ?', (event_id,)).fetchone()
    if known:
        if known[0] != digest:
            return INVALID
        return 'duplicate'
    db.execute('INSERT INTO seen VALUES (?, ?)', (event_id, digest))
    user = (event[fields.USER_ID],)
    order = (event_ms, event[fields.SOURCE_FILE], event[fields.SOURCE_ROW])
    previous = db.execute(
        'SELECT event_ms, source, seq FROM users WHERE user_id = ?', user
    ).fetchone()
    if event_ms < prior_max - allowed_lateness_ms or (previous and order < previous):
        return 'late'
    db.execute('INSERT OR REPLACE INTO users VALUES (?, ?, ?, ?)', (*user, *order))
    return 'accepted'


def rejection_reason(event, event_ms, key, run_id=None, *, wire_fields=None, live=False):
    if not event or event.get('_corrupt_record') is not None:
        return 'malformed_payload'
    source = action_source(event)
    replay_id = event.get('replay_run_id')
    if source in INTERACTIVE_SOURCES:
        if run_id is None or (replay_id is not None if live else replay_id != run_id):
            return 'invalid_replay_run'
        required = INTERACTIVE_REQUIRED
        if event.get('schema_version') == '2':
            renamed = {'event_time_utc': 'occurred_at', 'replay_time_utc': 'replay_clock_at',
                       'produced_at_utc': 'produced_at'}
            required = frozenset(renamed.get(name, name) for name in required)
        if wire_fields is None or required - wire_fields or event.get('schema_version') not in ('1', '2'):
            return 'invalid_message_fields'
        raw_session = event.get('raw_session_id') or ''
        event_id = event.get(fields.EVENT_ID) or ''
        user_id = event.get(fields.USER_ID)
        sequence = event.get('sequence')
        if sequence is None or sequence < (1 if source == 'web' else 0):
            return 'invalid_source_or_sequence'
        if key != raw_session or event.get('source_file') is not None or event.get('source_row') is not None:
            return 'invalid_kafka_key'
        if source == 'web':
            if not raw_session.startswith('web-') or not valid_uuid(raw_session[4:]):
                return 'invalid_kafka_key'
            if not event_id.startswith('web:') or not valid_uuid(event_id[4:]):
                return 'invalid_event_id'
            if user_id is not None and not re.fullmatch(r'web-[0-9]+', user_id):
                return 'invalid_user_id'
        else:
            match = re.fullmatch(r'load:([A-Za-z0-9_.-]+):([0-9]+)', event_id)
            if not match or int(match[2]) != sequence:
                return 'invalid_event_id'
            if not re.fullmatch(rf'load-{re.escape(match[1])}-[0-9]+', raw_session):
                return 'invalid_kafka_key'
            if not user_id or not re.fullmatch(r'load-[A-Za-z0-9_.-]+', user_id):
                return 'invalid_user_id'
        time_names = ('occurred_at', 'replay_clock_at', 'produced_at') if event.get('schema_version') == '2' else (
            'event_time_utc', 'replay_time_utc', 'produced_at_utc')
        if event_ms is None or not all(action_time_valid(event.get(name)) for name in time_names):
            return 'invalid_event_time'
        if event[fields.PRODUCT_ID] is None:
            return 'missing_product_id'
        if event.get(fields.EVENT_TYPE) not in ('view', 'cart', 'purchase'):
            return 'invalid_event_type'
        return None
    if live or (run_id is not None and replay_id not in (None, run_id)):
        return 'invalid_replay_run'
    source_file, source_row = replay_position(event)
    if not source_file or source_row is None or source_row < 0:
        return 'invalid_source_or_sequence'
    if event[fields.EVENT_ID] != f'{source_file}:{source_row}':
        return 'invalid_event_id'
    if event_ms is None:
        return 'invalid_event_time'
    replay_time = event.get('replay_clock_at', event.get('replay_time_utc'))
    if replay_time is not None and not action_time_valid(replay_time):
        return 'invalid_event_time'
    if not re.fullmatch(r'[0-9]+', str(event[fields.USER_ID])) or event[fields.PRODUCT_ID] is None:
        return 'missing_user_or_product_id'
    if event[fields.EVENT_TYPE] not in ('view', 'cart', 'purchase'):
        return 'invalid_event_type'
    if key != str(event[fields.USER_ID]):
        return 'invalid_kafka_key'
    return None


def decision_input(spark, args, include_web=False):
    raw = kafka_stream(spark, args, args.topic, live_decision=getattr(args, 'live_action_clock', False))
    return parsed_actions(raw, include_web=include_web)


def parsed_actions(raw, include_web=False):
    schema = EVENT_SCHEMA
    if include_web:
        # The team wire format sends IDs as decimal strings. Parse both the old numeric
        # replay format and the new string format without losing bigint precision.
        message_fields = {**EVENT_FIELDS, **ACTION_MESSAGE_FIELDS}
        message_fields[fields.USER_ID] = KAFKA_JSON_TYPES[fields.KAFKA_USER_ID_TYPE]
        for name in (fields.PRODUCT_ID, fields.CATEGORY_ID):
            message_fields[name] = StringType()
        schema = StructType([StructField(name, kind) for name, kind in message_fields.items()])
    schema = StructType([*schema.fields, StructField('_corrupt_record', StringType())])
    parsed = raw.withColumn('event', F.from_json('value', schema, {
        'mode': 'PERMISSIVE', 'columnNameOfCorruptRecord': '_corrupt_record'}))
    event_time = F.col(f'event.{fields.EVENT_TIME}')
    if include_web:
        v2 = F.col('event.schema_version') == '2'
        event_time = F.when(v2, F.col('event.occurred_at')).otherwise(
            F.coalesce(F.col('event.event_time_utc'), event_time))
        event = F.col('event').withField(fields.EVENT_TIME, event_time)
        for old, new in (('event_time_utc', 'occurred_at'), ('replay_time_utc', 'replay_clock_at'),
                         ('produced_at_utc', 'produced_at')):
            event = event.withField(old, F.when(v2, F.col(f'event.{new}')).otherwise(F.col(f'event.{old}')))
        for name in (fields.PRODUCT_ID, fields.CATEGORY_ID):
            event = event.withField(name, F.col(f'event.{name}').try_cast('bigint'))
        parsed = parsed.withColumn('event', event)
    return parsed.withColumn('event_ms', F.unix_millis(F.try_to_timestamp(event_time)))


def decision_message(args, batch_id, row, event, status, reason, session_id=None, judged_at=None):
    message = {'run_id': args.run_id, 'decision_batch': batch_id, 'status': status,
               'rejection_reason': reason, 'origin_partition': row.partition, 'origin_offset': row.offset,
               'origin_broker_ms': row.broker_ms, 'decision_ms': now_ms(), **event, 'session_id': session_id,
               'behavior_partition': row.partition, 'behavior_offset': row.offset, 'judge_result': RESULT[status],
               'judge_run_id': getattr(args, 'judge_run_id', None) or f'{args.run_id}-judge',
               'judge_batch_number': batch_id, 'judged_replay_time_utc': judged_at}
    key = row.key if status != INVALID else f'rejected:{row.partition}:{row.offset}'
    return key, json.dumps(message), row.partition, row.offset


def publish_decisions(spark, args, producer, outgoing):
    if producer is None:
        records = spark.createDataFrame(outgoing, 'key string, value string, partition int, origin_offset long')
        (records.coalesce(1).sortWithinPartitions('partition', 'origin_offset')
         .select('key', 'value', 'partition').write.format('kafka')
         .option('kafka.bootstrap.servers', args.kafka).option('topic', args.refined_topic)
         .option('kafka.acks', 'all').save())
    else:
        from confluent_kafka import KafkaException

        errors = []

        def on_delivery(error, _message):
            if error is not None:
                errors.append(error)

        atomic = args.decision_publisher == 'atomic'
        partial = args.fail == 'decision-partial-publish'
        if atomic:
            producer.begin_transaction()
        try:
            for key, value, partition, _ in (outgoing[-1:] if partial else outgoing):
                producer.produce(args.refined_topic, partition=partition, key=key.encode(), value=value.encode(),
                                 on_delivery=on_delivery)
            if producer.flush(30):
                raise TimeoutError('Kafka did not acknowledge all decisions')
            if errors:
                raise KafkaException(errors[0])
            if partial:
                raise RuntimeError('INJECTED_DECISION_PARTIAL_PUBLISH')
            if atomic:
                producer.commit_transaction(30)
        except Exception:
            if atomic:
                producer.abort_transaction(30)
            raise


def decision_producer(args):
    if args.decision_publisher in ('atomic', 'driver'):
        from confluent_kafka import Producer

        config = {'bootstrap.servers': args.kafka, 'acks': 'all', 'enable.idempotence': True,
                  'linger.ms': 5, 'delivery.timeout.ms': 30000}
        if args.decision_publisher == 'atomic':
            config['transactional.id'] = f"data06-decision-{args.refined_topic}"
        producer = Producer(config)
        if args.decision_publisher == 'atomic':
            producer.init_transactions(30)
        return producer
    return None


from datetime import datetime
import json
def replay_policy(spark, checkpoint, root, args):
    from checkpoint_paths import checkpoint_child, checkpoint_names, checkpoint_text
    if args.live_action_clock or args.run_id != 'nov-full-20261212':
        return None
    folder = root / 'key-order-v1'
    folder.mkdir(exist_ok=True)
    marker = folder / 'activation.json'
    expected = {'topic': args.topic, 'checkpoint': str(checkpoint), 'run': args.run_id,
                'policy': 'replay-key-order-v1'}
    if not marker.exists():
        # The old driver has exited (Recreate). Preserve the old rule for any
        # already planned batch, including uncommitted publications.
        loc = checkpoint_child(checkpoint, 'offsets')
        last = max(int(n) for n in checkpoint_names(spark, loc) if n.isdecimal())
        text = checkpoint_text(spark, checkpoint_child(loc, str(last)))
        offsets = next(json.loads(x)[args.topic] for x in text.splitlines()[2:]
                       if x and x != '-' and args.topic in json.loads(x))
        tmp = marker.with_suffix('.new')
        tmp.write_text(json.dumps(dict(expected, last_old=last, start=offsets), sort_keys=True))
        tmp.replace(marker)
    policy = json.loads(marker.read_text())
    if (any(policy.get(k) != v for k, v in expected.items()) or
            set(policy['start']) != set(map(str, range(6))) or
            any(type(x) is not int or x < 0 for x in policy['start'].values())):
        raise RuntimeError('Inconsistent replay policy marker')
    print('REPLAY_KEY_ORDER ' + json.dumps(policy), flush=True)
    return policy


def cleanup_frontier(root, policy, batch_id, payloads, boundary, allowed_seconds):
    if not policy or batch_id <= policy['last_old']:
        return boundary
    folder = root / 'key-order-v1'
    ends = boundary['origin_end_offsets']
    if set(ends) != set(policy['start']):
        raise ValueError('Origin partition set changed')
    prev = folder / f'{batch_id-1}.json'
    front = json.loads(prev.read_text())['front'] if prev.exists() else {}
    # Missing prior evidence can only delay cleanup, never advance it.
    cutoff = min(front.values()) - allowed_seconds*1000 if set(front)==set(ends) else None
    for row,event in payloads:
        p = str(row.partition)
        if not policy['start'][p] <= row.offset < ends[p]:
            raise ValueError('Outside versioned partition bounds')
        if row.status not in ('accepted','late'):
            continue
        stamp = int(datetime.fromisoformat(event['event_time'].replace('Z','+00:00')).timestamp()*1000)
        front[p] = max(front.get(p,stamp),stamp)
    receipt = {'front':front, 'cutoff':cutoff, 'ends':ends}
    path = folder / f'{batch_id}.json'
    if path.exists():
        if json.loads(path.read_text()) != receipt:
            raise RuntimeError('Non-deterministic cleanup frontier')
    else:
        tmp = path.with_suffix('.new')
        tmp.write_text(json.dumps(receipt,sort_keys=True))
        tmp.replace(path)
    return None if cutoff is None else dict(boundary,cutoff_ms=cutoff)




def spark_decision_worker(spark, args, root):
    from spark_decision import decisions

    if (root / 'bootstrap_history').exists() and not (root / 'bootstrap-manifest.json').exists():
        raise ValueError('Bootstrap is incomplete; do not start decision workers')

    checkpoint = selected_checkpoint(spark, root, 'decision-spark-checkpoint')
    contract_file = root / 'decision-spark-contract.json'
    if (root / 'decision.sqlite').exists() or (root / 'decision-checkpoint').exists():
        raise ValueError('Switching decision backends requires a new run ID and fresh topics/checkpoints')
    contract = [args.topic, args.refined_topic, args.allowed_lateness_seconds,
                'keyed-prior-batch-clock-v8-event-owner', args.judge_run_id, args.live_action_clock,
                args.decision_id_retention_seconds, args.decision_publisher]
    if args.decision_trim_shuffle_payload:
        contract.append('trim-shuffle-payload')
    if getattr(args, 'decision_owner_buckets', 1024) != 1024:
        contract.append({'event_owner_buckets': args.decision_owner_buckets})
    if getattr(args, 'decision_inline_metadata', False):
        contract.append('inline-metadata-v1')
    initial_sessions = None
    if not args.live_action_clock and (root / 'bootstrap_history').exists():
        from bootstrap_redis import assigned_seed_events
        seed = assigned_seed_events(spark.read.format('delta').load(str(root / 'bootstrap_history')))
        latest = Window.partitionBy('user_id').orderBy(F.desc('event_time'), F.desc('source'), F.desc('event_seq'))
        initial_sessions = (seed.withColumn('_last', F.row_number().over(latest)).where('_last = 1')
            .select(F.to_json(F.array(F.lit('replay'), F.lit(args.run_id), F.col('user_id').cast('string')))
                    .alias('decision_group'), F.unix_millis('event_time').alias('event_ms'),
                    'source', F.col('event_seq').alias('seq'), 'session_id'))
        contract.append('bootstrap-initial-sessions-v1')
    try:
        with contract_file.open('x', encoding='utf-8') as stream:
            json.dump(contract, stream)
    except FileExistsError:
        if json.loads(contract_file.read_text(encoding='utf-8')) != contract:
            raise ValueError('Changing decision topics or rules requires a new run ID and checkpoint')

    spark.conf.set('spark.sql.streaming.stateStore.providerClass',
                   'org.apache.spark.sql.execution.streaming.state.RocksDBStateStoreProvider')
    if args.decision_state_partitions is not None:
        spark.conf.set('spark.sql.shuffle.partitions', str(args.decision_state_partitions))
    if args.decision_changelog:
        spark.conf.set('spark.sql.streaming.stateStore.rocksdb.changelogCheckpointing.enabled', 'true')
    # This query reads the watermark as a clock and does not register Spark timers.
    spark.conf.set('spark.sql.streaming.noDataMicroBatches.enabled', 'false')
    policy = replay_policy(spark, checkpoint, root, args)
    classified = decisions(decision_input(spark, args, include_web=True), args.allowed_lateness_seconds * 1000, args.run_id,
                           getattr(args, 'live_action_clock', False),
                           seen_retention_ms=args.decision_id_retention_seconds * 1000,
                           owner_buckets=getattr(args, 'decision_owner_buckets', 1024),
                           inline_metadata=getattr(args, 'decision_inline_metadata', False),
                           trim_shuffle_payload=args.decision_trim_shuffle_payload,
                           cache_last_order=args.decision_cache_last_order, initial_sessions=initial_sessions, replay_after=policy['start'] if policy else None)
    producer = decision_producer(args)

    def process(batch, batch_id):
        collect_started = now_ms()
        if args.decision_collection == 'arrow':
            from pyspark.sql import Row

            rows = [Row(**record) for record in batch.toArrow().to_pylist()]
        else:
            rows = batch.collect()
        collected = now_ms()
        if not rows:
            return
        rows.sort(key=lambda row: (row.partition, row.offset))
        payloads = [(row, json.loads(row.event_json)) for row in rows]
        judged_at = batch_replay_time((event, row.status) for row, event in payloads)
        outgoing = [decision_message(args, batch_id, row, event, row.status, row.rejection_reason,
                                     row.session_id, judged_at)
                    for row, event in payloads]
        from session_lifecycle import batch_boundary
        boundary = batch_boundary(spark, checkpoint, batch_id, args.topic, args.allowed_lateness_seconds)
        boundary = cleanup_frontier(root, policy, batch_id, payloads, boundary, args.allowed_lateness_seconds)
        outgoing = [(key, json.dumps({**json.loads(value), 'session_cleanup_boundary': boundary}), partition, offset)
                    for key, value, partition, offset in outgoing]
        publish_started = now_ms()
        publish_decisions(spark, args, producer, outgoing)
        if args.benchmark_progress:
            print('DATA06_KEYED_TIMING ' + json.dumps({
                'batch': batch_id, 'collect_started_ms': collect_started, 'collected_ms': collected,
                'publish_started_ms': publish_started, 'acked_ms': now_ms(),
                'rows': [[row.broker_ms, row.classified_ms, row.classify_us] for row in rows],
                'origin_rows': [[row.partition, row.offset, row.broker_ms, row.classified_ms, row.classify_us] for row in rows],
            }), flush=True)
        if args.fail == 'decision-after-publish' and batch_id >= args.fail_decision_after_batch:
            raise RuntimeError('INJECTED_DECISION_AFTER_PUBLISH')

    try:
        run_query(classified, checkpoint, process, args)
    finally:
        if producer is not None:
            producer.flush(5)


def decision_worker(spark, args, root):
    if args.decision_state_store == 'spark':
        spark_decision_worker(spark, args, root)
        return
    if (root / 'decision-spark-contract.json').exists():
        raise ValueError('Switching decision backends requires a new run ID and fresh topics/checkpoints')
    parsed = decision_input(spark, args)
    contract = json.dumps([args.topic, args.refined_topic, args.allowed_lateness_seconds, DECISION_POLICY])
    state_path = root / 'decision.sqlite'
    checkpoint = root / 'decision-checkpoint'
    if (checkpoint / 'commits').exists() and not state_path.exists():
        raise RuntimeError('Decision checkpoint exists without its local state database')

    producer = decision_producer(args)

    def process(batch, batch_id):
        entered = now_ms()
        with closing(decision_state(state_path, contract)) as db, db:
            latest = db.execute('SELECT MAX(batch) FROM completed').fetchone()[0]
            if latest is not None and latest >= batch_id:
                return
            partition_times = dict(db.execute('SELECT partition, last_event_ms FROM partition_clock'))
            outgoing = []
            updated_partitions = set()
            # The Kafka trigger bounds the batch. Sort locally to avoid a Spark shuffle.
            read_started = now_ms()
            rows = sorted(batch.collect(), key=lambda row: (row.partition, row.offset))
            read_ended = now_ms()
            for row in rows:
                event = row.event.asDict() if row.event else {}
                reason = rejection_reason(event, row.event_ms, row.key)
                event.pop('_corrupt_record', None)
                status = INVALID
                if reason is None:
                    # Compare only with records already seen in this partition's stable offset order.
                    prior_max = partition_times.get(row.partition, -(2**63))
                    status = classify(db, event, row.event_ms, prior_max, args.allowed_lateness_seconds * 1000)
                    if status == INVALID:
                        reason = 'conflicting_event_payload'
                    else:
                        partition_times[row.partition] = max(prior_max, row.event_ms)
                        updated_partitions.add(row.partition)
                outgoing.append(decision_message(args, batch_id, row, event, status, reason))
            if not outgoing:
                return
            publish_started = now_ms()
            publish_decisions(spark, args, producer, outgoing)
            if args.benchmark_progress:
                print('DATA06_DECISION_PROFILE ' + json.dumps({
                    'batch': batch_id, 'entered_ms': entered, 'read_start_ms': read_started,
                    'read_end_ms': read_ended, 'publish_start_ms': publish_started, 'acked_ms': now_ms(),
                    'positions': [[row.partition, row.offset] for row in rows],
                }), flush=True)
            if args.fail == 'decision-after-publish' and batch_id >= args.fail_decision_after_batch:
                raise RuntimeError('INJECTED_DECISION_AFTER_PUBLISH')
            # On failed publication SQLite rolls back. A retry may publish copies.
            db.executemany('INSERT OR REPLACE INTO partition_clock VALUES (?, ?)',
                           ((partition, partition_times[partition]) for partition in updated_partitions))
            db.execute('INSERT INTO completed VALUES (?)', (batch_id,))

    try:
        run_query(parsed, checkpoint, process, args)
    finally:
        if producer is not None:
            producer.flush(5)


def refined_rows(frame):
    schema = (', '.join(f'{name} {kind.simpleString()}' for name, kind in {**EVENT_FIELDS, **ACTION_MESSAGE_FIELDS,
                                   fields.USER_ID: KAFKA_JSON_TYPES[fields.KAFKA_USER_ID_TYPE]}.items())
              + ', run_id string, decision_batch long, status string, rejection_reason string, session_id string'
              + ', origin_partition int, origin_offset long'
              + ', origin_broker_ms long, decision_ms long')
    return (frame.select(F.col('partition').alias('refined_partition'), F.col('offset').alias('refined_offset'),
                         F.col('broker_ms').alias('refined_broker_ms'),
                         F.from_json('value', schema, {'mode': 'FAILFAST'}).alias('record'))
            .select('refined_partition', 'refined_offset', 'refined_broker_ms', 'record.*'))


REDIS_APPLY = """
local current = redis.call('GET', KEYS[1])
if current then
    local state = cjson.decode(current)
    if state.origin_partition ~= cjson.null and tostring(state.origin_partition) ~= ARGV[1] then
        return redis.error_reply('User changed Kafka partition within one replay')
    end
    if state.origin_offset ~= cjson.null and (string.len(state.origin_offset) > string.len(ARGV[2])
       or (string.len(state.origin_offset) == string.len(ARGV[2]) and state.origin_offset >= ARGV[2])) then
        return 0
    end
end
if (current or '') ~= ARGV[3] then
    return redis.error_reply('Concurrent writer for this user')
end
if #KEYS > 1 then
    local kind = redis.call('TYPE', KEYS[2]).ok
    local list_kind = redis.call('TYPE', KEYS[3]).ok
    if (kind ~= 'none' and kind ~= 'hash') or (list_kind ~= 'none' and list_kind ~= 'list') then
        return redis.error_reply('Session key has the wrong type')
    end
    local owner = redis.call('HGET', KEYS[2], 'run_id')
    if owner and owner ~= ARGV[5] then
        return redis.error_reply('Use a separate Redis database for each replay')
    end
    local ttl = tonumber(ARGV[6])
    local actions = cjson.decode(ARGV[7])
    local previous_owner = KEYS[8] ~= '' and redis.call('HGET', KEYS[8], 'run_id') or false
    if not ttl or ttl < 1 or #actions > 5 or (previous_owner and previous_owner ~= ARGV[5]) then
        return redis.error_reply('Invalid session write')
    end
    local available_at = redis.call('HGET', KEYS[5], 'replay_time_utc')
    if not available_at and ARGV[22] ~= '' then available_at = ARGV[22] end
    local recent = cjson.decode(ARGV[12])
    for _, index in ipairs({4, 6, 12}) do
        local target = redis.call('TYPE', KEYS[index]).ok
        if target ~= 'none' and target ~= (index == 4 and 'hash' or 'list') then
            return redis.error_reply('Online feature key has the wrong type')
        end
    end
    local purchases = {}
    for _, index in ipairs({7, 11}) do
        if KEYS[index] ~= '' then
            local kind = redis.call('TYPE', KEYS[index]).ok
            if kind ~= 'none' and kind ~= 'hash' then return redis.error_reply('Purchase key has the wrong type') end
            local items = cjson.decode(redis.call('HGET', KEYS[index], 'items') or '{}')
            local positions = cjson.decode(redis.call('HGET', KEYS[index], 'last_positions') or '{}')
            for product, at in pairs(items) do if at <= ARGV[20] then items[product] = nil end end
            if ARGV[14] ~= '' then
                if not items[ARGV[14]] or items[ARGV[14]] < ARGV[15] then items[ARGV[14]] = ARGV[15] end
                local previous = positions[ARGV[1]]
                local offset = previous and string.match(previous, ':(%d+)$')
                if not offset or #offset < #ARGV[2] or (#offset == #ARGV[2] and offset < ARGV[2]) then
                    positions[ARGV[1]] = ARGV[9]
                end
            end
            purchases[index] = {items, positions}
        end
    end
""" + PREPARE_INTEREST + WRITE_INTEREST + """
    -- Daily interest has its own replay guard. Complete user writes before any session position.
    for index, value in pairs(purchases) do
        redis.call('HSET', KEYS[index], 'items', cjson.encode(value[1]), 'last_positions', cjson.encode(value[2]))
        redis.call('EXPIRE', KEYS[index], 2592000)
    end
    local clock = redis.call('TIME')
    local expires = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000) + ttl * 1000
    redis.call('HSET', KEYS[2], 'run_id', ARGV[5], 'features', ARGV[8], 'feature_revision', ARGV[9],
               'origin_partition', ARGV[1], 'origin_offset', ARGV[2], 'purchased', ARGV[10], 'as_of', ARGV[11])
    if available_at then
        redis.call('HSET', KEYS[2], 'available_at', available_at)
    else
        redis.call('HDEL', KEYS[2], 'available_at')
    end
    redis.call('DEL', KEYS[3])
    for _, action in ipairs(actions) do redis.call('RPUSH', KEYS[3], action) end
    redis.call('PEXPIREAT', KEYS[2], expires)
    if #actions > 0 then redis.call('PEXPIREAT', KEYS[3], expires) end
    redis.call('DEL', KEYS[6])
    for _, item in ipairs(recent) do redis.call('RPUSH', KEYS[6], item) end
    if #recent > 0 then redis.call('PEXPIREAT', KEYS[6], expires) end
    local history = cjson.decode(ARGV[21])
    local n = #history
    local append_only = n > 1 and redis.call('LLEN', KEYS[12]) == n - 1
    if append_only then
        local prior = redis.call('LRANGE', KEYS[12], 0, -1)
        for i = 1, n - 1 do
            if prior[i] ~= history[i] then append_only = false; break end
        end
    end
    if append_only then
        redis.call('RPUSH', KEYS[12], history[n])
    else
        redis.call('DEL', KEYS[12])
        for i = 1, n, 128 do
            redis.call('RPUSH', KEYS[12], unpack(history, i, math.min(i + 127, n)))
        end
    end
    redis.call('PEXPIREAT', KEYS[12], expires)
    -- An older visit remains readable until the global late cutoff is safe.
    redis.call('HSET', KEYS[4], 'session_id', ARGV[13], 'processed_position', ARGV[9],
               'feature_revision', ARGV[9], 'last_accepted_at', ARGV[11], 'purchased', ARGV[10])
    redis.call('PEXPIREAT', KEYS[4], expires)
    if day_notice then redis.log(redis.LOG_WARNING, 'interest_day: ' .. day_notice) end
end
redis.call('SET', KEYS[1], ARGV[4])
return 1
"""


def next_user_state(previous, event):
    features = previous.get('features', {})
    now = parse_time(getattr(event, fields.EVENT_TIME))
    event_id = getattr(event, fields.EVENT_ID)
    is_interactive = getattr(event, 'source', None) in INTERACTIVE_SOURCES
    source_file = (getattr(event, 'source_file', None) or getattr(event, fields.SOURCE_FILE))
    source_row = (event.sequence if is_interactive else getattr(event, 'source_row', None))
    if source_row is None:
        source_row = getattr(event, fields.SOURCE_ROW)
    event_type = getattr(event, fields.EVENT_TYPE)
    product_id = getattr(event, fields.PRODUCT_ID)
    last = parse_time(previous['event_time']) if previous else None
    if last and now < last:
        raise ValueError('Accepted events must be in time order for this feature calculation')
    new_session = last is None or now - last > timedelta(minutes=30)
    session_start = event_id if new_session else features['session_start_event_id']
    decided_session = getattr(event, 'session_id', None)
    if decided_session is not None:
        session_start = decided_session
        new_session = session_start != features.get('session_start_event_id')
    if previous and 'history' not in previous:
        raise ValueError('Redis state uses the old schema; rebuild from Delta before resuming')
    history = previous.get('history', [])
    if history:
        prior = history[-1]
        order = (now, source_file, source_row)
        previous_order = (last, prior['source'], prior['event_seq'])
        same_order_has_later_offset = (previous.get('origin_offset') is not None
                                       and event.origin_offset is not None
                                       and event.origin_offset > int(previous['origin_offset']))
        if order < previous_order or (order == previous_order and not same_order_has_later_offset):
            raise ValueError('Accepted event overlaps or precedes the Redis seed')
    history_cutoff = now - timedelta(days=7)
    history = [row for row in history if row['session_start_event_id'] == session_start or
               parse_time(row['event_time']) >= history_cutoff]
    at = utc_string(now)
    history.append({'event_id': event_id, 'source': source_file, 'event_seq': source_row,
                    'event_time': at, 'event_type': event_type, 'product_id': product_id,
                    'user_id': str(event.user_id) if event.user_id is not None else None,
                    'origin_type': getattr(event, 'source', None) if is_interactive else 'replay',
                    'raw_session_id': getattr(event, 'raw_session_id', None),
                    'sequence': getattr(event, 'sequence', None),
                    'behavior_partition': event.origin_partition, 'behavior_offset': event.origin_offset,
                    'session_start_event_id': session_start})
    views = set() if new_session else set(features['viewed_product_ids'])
    carts = set() if new_session else set(features['carted_product_ids'])
    cutoff = (now - timedelta(days=30)).timestamp()
    purchases = {item: at for item, at in previous.get('purchases', {}).items() if at > cutoff}
    if event_type == 'view':
        views.add(product_id)
    elif event_type == 'cart':
        carts.add(product_id)
    else:
        purchases[str(product_id)] = now.timestamp()
    return {'origin_partition': event.origin_partition,
            'origin_offset': None if event.origin_offset is None else str(event.origin_offset),
            'refined_offset': None if event.refined_offset is None else str(event.refined_offset),
            'event_time': at, 'purchases': purchases, 'history': history,
            'features': {'event_count': features.get('event_count', 0) + 1, 'last_event_id': event_id,
                         'last_event_time': now.strftime('%Y-%m-%dT%H:%M:%SZ'),
                         'session_start_event_id': session_start,
                         'viewed_product_ids': sorted(views), 'carted_product_ids': sorted(carts),
                         'purchased_product_ids_30d': sorted(map(int, purchases))}}


def redis_input_state(raw, event):
    previous = load_user_state(raw) if raw else {}
    if previous and previous['origin_partition'] not in (None, event.origin_partition):
        raise ValueError('User changed Kafka partition within one replay')
    if previous and previous['origin_offset'] is not None and int(previous['origin_offset']) >= event.origin_offset:
        return None
    return previous


def redis_message_key(event):
    if getattr(event, 'source', None) in INTERACTIVE_SOURCES:
        return event.raw_session_id
    return str(getattr(event, fields.USER_ID))


CURRENT_SESSION_POSITION = """
local previous = redis.call('HGET', KEYS[1], 'processed_position')
if previous then
    local prefix, offset = string.match(previous, '^(.*:)(%d+)$')
    if prefix ~= ARGV[1] then
        return redis.error_reply('Current session changed run or partition')
    end
    if #offset > #ARGV[2] or (#offset == #ARGV[2] and offset >= ARGV[2]) then return 0 end
end
if ARGV[4] ~= '' then
    local session_changed = redis.call('HGET', KEYS[1], 'session_id') ~= ARGV[4]
    redis.call('HSET', KEYS[1], 'session_id', ARGV[4], 'last_accepted_at', ARGV[5],
               'feature_revision', ARGV[1] .. ARGV[2])
    if session_changed or ARGV[6] == '1' then redis.call('HSET', KEYS[1], 'purchased', ARGV[6]) end
end
redis.call('HSET', KEYS[1], 'processed_position', ARGV[1] .. ARGV[2])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
return 1
"""


def record_filtered_positions(client, run_id, events, ttl):
    update = client.register_script(CURRENT_SESSION_POSITION)
    with client.pipeline(transaction=False) as pipe:
        for event in events:
            update(keys=[f'rec:feat:current_session:{redis_message_key(event)}'],
                   args=[f'{run_id}:{event.origin_partition}:', event.origin_offset, ttl, '', '', 0], client=pipe)
        pipe.execute()


def record_session_positions(client, run_id, events, ttl):
    if not events:
        return
    update = client.register_script(CURRENT_SESSION_POSITION)
    with client.pipeline(transaction=False) as pipe:
        for event in sorted(events, key=lambda row: (row.origin_partition, row.origin_offset)):
            session_id = event.session_id if event.status == 'accepted' else ''
            if event.status == 'accepted' and not session_id:
                continue  # SQLite comparison records do not assign a serving session.
            at = utc_string(parse_time(getattr(event, fields.EVENT_TIME))) if session_id else ''
            update(keys=[f'rec:feat:current_session:{redis_message_key(event)}'],
                   args=[f'{run_id}:{event.origin_partition}:', event.origin_offset, ttl,
                         session_id or '', at, int(getattr(event, fields.EVENT_TYPE) == 'purchase')], client=pipe)
        pipe.execute()


def apply_recent_actions(client, apply, run_id, events, publish_latency, requests):
    applied = skipped = 0
    for event in events:
        user_id = getattr(event, fields.USER_ID)
        message_key = redis_message_key(event)
        key = user_key(run_id, message_key)
        raw = client.get(key)
        previous = redis_input_state(raw, event)
        if previous is None:
            skipped += 1
            continue
        session_id = getattr(event, 'session_id', None)
        if not session_id:
            raise ValueError('Recent actions require Spark-assigned session IDs')
        old_session = previous.get('features', {}).get('session_start_event_id')
        current_session = old_session == session_id
        session_key, list_key = session_keys(session_id)
        if client.hget(session_key, 'run_id') not in (None, run_id):
            raise ValueError('Use a separate Redis database for each replay')
        actions = [json.loads(item) for item in client.lrange(list_key, 0, -1)] if current_session else []
        revision = f'{run_id}:{event.origin_partition}:{event.origin_offset}'
        if current_session and (actions[-1]['seq'] if actions else 0) != previous.get('recent_action_seq'):
            if client.hget(session_key, 'feature_revision') not in (None, revision):
                raise ValueError('Recent actions need to be restored before resuming this session')
            # A partial Redis script may have advanced the list before the session position.
            # Compute the retry from the preceding fully applied message's history.
            actions = actions_from_history(previous['history'], session_id)
            if (actions[-1]['seq'] if actions else 0) != previous.get('recent_action_seq'):
                raise ValueError('Committed recent action sequence does not match its history')
        lookup = now_ms()
        state = next_user_state(previous, event)
        actions = apply_list_event(actions, event)
        event_type = getattr(event, fields.EVENT_TYPE)
        purchased = current_session and previous.get('session_purchased', False)
        state['session_purchased'] = purchased or event_type == 'purchase'
        state['recent_action_seq'] = actions[-1]['seq'] if actions else 0
        recent = list(dict.fromkeys(str(row['product_id']) for row in reversed(state['history'])
                                    if row['event_type'] == 'view'
                                    and row['session_start_event_id'] == session_id))[:20]
        keys = [key, session_key, list_key, f'rec:feat:current_session:{message_key}', f'rec:clock:{run_id}',
                session_key + ':recent', f'rec:feat:user:{user_id}:purchased' if user_id is not None else '']
        keys.extend(session_keys(old_session) if old_session and not current_session else ('', ''))
        computed = now_ms()
        if event_type in ACTION_TYPES and not purchased:
            requests.publish(run_id, event, session_id, actions)
        purchased_item = str(getattr(event, fields.PRODUCT_ID)) if event_type == 'purchase' else ''
        purchase_time = parse_time(state['event_time']).isoformat(timespec='microseconds')
        at = parse_time(purchase_time)
        keys.append(f'rec:feat:user:{user_id}:interest_day:{at.date().isoformat()}')
        raw_session = getattr(event, 'raw_session_id', None)
        keys.extend((f'rec:feat:browser:{raw_session}:purchased'
                     if getattr(event, 'source', None) in INTERACTIVE_SOURCES and raw_session else '',
                     session_key + ':events'))
        day_product = str(getattr(event, fields.PRODUCT_ID)) if user_id is not None else ''
        day_ttl = int(os.getenv('DATA06_INTEREST_DAY_TTL_SECONDS', '25920'))
        if day_ttl < 1:
            raise ValueError('Interest day TTL must be positive')
        if apply(keys=keys, args=[event.origin_partition, event.origin_offset, raw or '', dump_user_state(state),
                                 run_id, requests.ttl, json.dumps([json.dumps(item) for item in actions]),
                                 json.dumps(state['features']), revision, int(state['session_purchased']),
                                 state['event_time'], json.dumps(recent), session_id, purchased_item, purchase_time,
                                 day_product, event_type, int(at.timestamp() * 1000), day_ttl,
                                 (at - timedelta(days=30)).isoformat(timespec='microseconds'),
                                 json.dumps([json.dumps(row) for row in session_events(state, session_id)]),
                                 utc_string(datetime.now().astimezone())
                                 if int(client.connection_pool.connection_kwargs.get('db', 0)) == 1 else '']):
            applied += 1
            publish_latency(event, lookup, computed, now_ms())
        else:
            skipped += 1
    return applied, skipped


def apply_redis_pipeline(client, apply, run_id, events, publish_latency, requests=None):
    if requests is None and events and all(getattr(event, 'session_id', None) for event in events):
        from types import SimpleNamespace
        requests = SimpleNamespace(ttl=3600, publish=lambda *args: False)
    if requests is not None:
        return apply_recent_actions(client, apply, run_id, events, publish_latency, requests)
    if not events:
        return 0, 0
    keys = list(dict.fromkeys(user_key(run_id, redis_message_key(event)) for event in events))
    current = dict(zip(keys, client.mget(keys)))
    lookup_ended = now_ms()
    pending = []
    skipped = 0
    with client.pipeline(transaction=False) as pipe:
        for event in events:
            key = user_key(run_id, redis_message_key(event))
            raw = current[key]
            previous = redis_input_state(raw, event)
            if previous is None:
                skipped += 1
                continue
            payload = dump_user_state(next_user_state(previous, event))
            current[key] = payload
            apply(keys=[key], args=[event.origin_partition, event.origin_offset, raw or '', payload], client=pipe)
            pending.append((event, now_ms()))
        replies = pipe.execute()
    acked = now_ms()
    applied = 0
    for (event, computed), reply in zip(pending, replies, strict=True):
        if reply:
            applied += 1
            publish_latency(event, lookup_ended, computed, acked)
        else:
            skipped += 1
    return applied, skipped


def redis_recovery_plan(args):
    recovery = json.loads(args.redis_recovery.read_text()) if args.redis_recovery else None
    if recovery and (recovery['run_id'] != args.run_id or recovery['refined_topic'] != args.refined_topic):
        raise ValueError('Recovery boundary belongs to another replay')
    if recovery and not re.fullmatch(r'[a-f0-9]{32}', recovery['generation']):
        raise ValueError('Invalid recovery generation')
    return recovery


def in_recovery_snapshot(recovery, refined_partition, refined_offset, origin_partition, origin_offset):
    if not recovery or refined_offset >= recovery['boundary'][str(refined_partition)]:
        return False
    behavior = recovery.get('behavior_boundary')
    return behavior is None or origin_offset < behavior[str(origin_partition)]


def redis_worker(spark, args, root):
    recovery = redis_recovery_plan(args)
    starting = json.dumps({args.refined_topic: recovery['restart_offsets']}) if recovery else 'earliest'
    checkpoint = selected_checkpoint(spark, root,
        f"redis-recovery-{recovery['generation']}" if recovery else 'redis-checkpoint')
    frame = refined_rows(kafka_stream(spark, args, args.refined_topic, starting))
    requests = serving_requests(args)
    with connect_redis(args.redis_url, decode_responses=True, socket_timeout=5,
                       db=1 if getattr(args, 'live_action_clock', False) else 0) as client:
        apply = client.register_script(REDIS_APPLY)

        def process(batch, batch_id):
            skipped, applied, boundary_skipped = 0, 0, 0
            entered = now_ms()
            started = perf_counter()
            rows = sorted(batch.where("status IN ('accepted', 'late', 'duplicate')").collect(),
                          key=lambda event: (event.refined_partition, event.refined_offset))
            accepted = [event for event in rows if event.status == 'accepted']
            collected = perf_counter()
            read_ended = now_ms()
            profile = []
            eligible = []
            for event in accepted:
                if in_recovery_snapshot(recovery, event.refined_partition, event.refined_offset,
                                        event.origin_partition, event.origin_offset):
                    boundary_skipped += 1
                else:
                    eligible.append(event)

            def publish_latency(event, lookup_ended, computed, acked):
                point = [event.origin_broker_ms, event.decision_ms, event.refined_broker_ms, acked]
                print('DATA06_LATENCY ' + json.dumps(point), flush=True)
                if args.benchmark_progress:
                    profile.append([event.refined_broker_ms, entered, read_ended, lookup_ended, computed, acked])

            if requests is not None or (args.redis_batch_writes and not args.fail):
                if args.fail == 'redis-after-first':
                    eligible = eligible[:1]
                applied, skipped = apply_redis_pipeline(client, apply, args.run_id, eligible, publish_latency,
                                                       requests=requests)
                if args.fail == 'redis-after-first' and applied:
                    raise RuntimeError('INJECTED_REDIS_AFTER_FIRST')
            else:
                for event in eligible:
                    key = user_key(args.run_id, redis_message_key(event))
                    raw = client.get(key)
                    lookup_ended = now_ms()
                    previous = redis_input_state(raw, event)
                    if previous is None:
                        skipped += 1
                        continue
                    payload = dump_user_state(next_user_state(previous, event))
                    computed = now_ms()
                    if apply(keys=[key], args=[event.origin_partition, event.origin_offset, raw or '', payload]):
                        applied += 1
                        acked = now_ms()
                        publish_latency(event, lookup_ended, computed, acked)
                        if args.trace_revisions:
                            print('DATA06_REDIS_REVISION ' + json.dumps([
                                event.refined_partition, event.refined_offset, event[fields.USER_ID], acked,
                                load_user_state(payload)]), flush=True)
                    if args.fail == 'redis-after-first' and applied == 1:
                        raise RuntimeError('INJECTED_REDIS_AFTER_FIRST')
            record_session_positions(client, args.run_id, [
                event for event in rows
                if not in_recovery_snapshot(recovery, event.refined_partition, event.refined_offset,
                                            event.origin_partition, event.origin_offset)
            ], args.session_safety_ttl_seconds or 3600)
            stats = {'batch': batch_id, 'applied': applied, 'skipped': skipped}
            if recovery:
                stats['boundary_skipped'] = boundary_skipped
            if args.benchmark_progress:
                stats['collect_sort_ms'] = round((collected - started) * 1000, 2)
                stats['apply_loop_ms'] = round((perf_counter() - collected) * 1000, 2)
                if profile:
                    print('DATA06_REDIS_PROFILE ' + json.dumps({'batch': batch_id, 'points': profile}), flush=True)
            print('DATA06_REDIS ' + json.dumps(stats), flush=True)

        run_query(frame, checkpoint, process, args)


def delta_exists(spark, path):
    if isinstance(path, Path):
        return (path / '_delta_log').is_dir()
    context = spark.sparkContext
    log = context._jvm.org.apache.hadoop.fs.Path(f'{path}/_delta_log')
    return log.getFileSystem(context._jsc.hadoopConfiguration()).exists(log)


def delta_merge(frame, path, keys):
    # Restrict the target scan to the input offsets. Insert-only merges otherwise
    # revisit the entire accumulated table on every streaming trigger.
    offset_key = next((key for key in keys if key in
                       {'offset', 'origin_offset', 'behavior_offset'}), None)
    event_id_pruning = (os.getenv('DATA06_DELTA_EVENT_ID_PRUNING', '0') == '1'
                        and str(path).rstrip('/').rsplit('/', 1)[-1] == 'refined'
                        and set(keys) == {'origin_partition', 'origin_offset'}
                        and 'event_id' in frame.columns)
    id_bounds = None
    if offset_key is not None:
        aggregates = [F.min(offset_key), F.max(offset_key)]
        if event_id_pruning:
            aggregates.extend((F.min('event_id'), F.max('event_id'),
                               F.count(F.lit(1)) - F.count('event_id')))
        bounds = frame.agg(*aggregates).first()
        minimum, maximum = bounds[0], bounds[1]
        if minimum is None:
            return
        if event_id_pruning:
            id_bounds = (bounds[2], bounds[3], bool(bounds[4]))
    elif frame.isEmpty():
        return
    table = f'delta.`{path}`'
    if not delta_exists(frame.sparkSession, path):
        frame.limit(0).write.format('delta').mode('errorifexists').save(str(path))
    frame.createOrReplaceTempView('incoming_refined')
    condition = ' AND '.join(f't.{key} <=> s.{key}' for key in keys)
    if offset_key is not None:
        condition += f' AND t.{offset_key} BETWEEN {int(minimum)} AND {int(maximum)}'
    if id_bounds is not None:
        minimum_id, maximum_id, has_null = id_bounds
        # A Kafka original position has an immutable payload, including event_id.
        # event_id is inside the existing stats columns; origin_offset is not.
        # UTF-8 hex literals avoid SQL injection/escaping for malformed IDs.
        if minimum_id is None:
            id_condition = 't.event_id IS NULL'
        else:
            def literal(value):
                return "decode(unhex('" + value.encode('utf8').hex() + "'), 'UTF-8')"
            id_condition = f't.event_id BETWEEN {literal(minimum_id)} AND {literal(maximum_id)}'
            if has_null:
                id_condition = '(t.event_id IS NULL OR ' + id_condition + ')'
        condition += ' AND (' + id_condition + ')'
    started = now_ms()
    try:
        frame.sparkSession.sql(
            f'MERGE INTO {table} t USING incoming_refined s ON {condition} WHEN NOT MATCHED THEN INSERT *'
        )
    finally:
        frame.sparkSession.catalog.dropTempView('incoming_refined')
    if isinstance(path, str):
        print('DATA06_S3_MERGE ' + json.dumps(
            {'path': path, 'started_ms': started, 'finished_ms': now_ms()}), flush=True)


def write_action_contract(raw, clean_input, root, args):
    live = getattr(args, 'live_action_clock', False)
    raw_name = 'bronze_behavior_live' if live else 'bronze_behavior'
    clean_name = 'silver_behavior_live' if live else 'silver_behavior'
    delta_merge(behavior_rows(raw, args.run_id), action_table(root, raw_name),
                ('behavior_partition', 'behavior_offset'))
    clean = behavior_rows(clean_input, args.run_id, clean=True)
    window = Window.partitionBy('behavior_partition', 'behavior_offset').orderBy('clean_offset')
    clean = clean.withColumn('_first', F.row_number().over(window)).where('_first = 1').drop('_first').persist()
    try:
        delta_merge(clean, action_table(root, clean_name), ('behavior_partition', 'behavior_offset'))
        write_history(clean, action_table(root, GOLD_TABLE), run_id=args.run_id,
                      version=args.feature_version, price_bands=args.feature_price_bands,
                      dwell_cap_ms=args.feature_dwell_cap_ms, exists=delta_exists, merge=delta_merge)
    finally:
        clean.unpersist(blocking=True)


def delta_worker(spark, args, root):
    from delta_memory import cleanup_interval, release_batch
    interval = cleanup_interval()
    live = getattr(args, 'live_action_clock', False)
    cache_paths = [action_table(root, name) for name in (
        'bronze_behavior_live' if live else 'bronze_behavior',
        'silver_behavior_live' if live else 'silver_behavior',
        GOLD_TABLE, 'raw', 'refined', 'rejected')]
    ensure_gold_ready(lambda name: delta_exists(spark, action_table(root, name)))
    config = [args.feature_version, args.feature_price_bands, args.feature_dwell_cap_ms]
    if args.live_action_clock:
        config.append('actual-time-actions')
    contract = root / 'feature-history-contract.json'
    try:
        with contract.open('x', encoding='utf-8') as stream:
            json.dump(config, stream)
    except FileExistsError:
        if json.loads(contract.read_text(encoding='utf-8')) != config:
            raise ValueError('Changing the feature definition requires a new run and checkpoint')
    limit = getattr(args, 'delta_batch_size', None) or args.batch_size
    print('DATA06_DELTA_CONFIG ' + json.dumps({'max_offsets_per_trigger': limit,
        'subscribed_topics': [args.topic, args.refined_topic], 'trigger': args.trigger}), flush=True)
    frame = kafka_stream(spark, args, f'{args.topic},{args.refined_topic}', max_offsets=limit)

    def process(batch, _batch_id):
        batch.persist()
        try:
            if args.fail == 'delta-before-write' and not batch.isEmpty():
                raise RuntimeError('INJECTED_DELTA_BEFORE_WRITE')
            raw = batch.where(F.col('topic') == args.topic)
            clean_input = batch.where(F.col('topic') == args.refined_topic)
            write_action_contract(raw, clean_input, root, args)
            # Older verification and recovery tools still read these compatibility tables.
            delta_merge(raw, action_table(root, 'raw'), ('partition', 'offset'))
            refined = refined_rows(clean_input)
            by_origin = Window.partitionBy('origin_partition', 'origin_offset').orderBy('refined_offset')
            first_copies = refined.withColumn('n', F.row_number().over(by_origin)).where('n = 1').drop('n')
            origin = ('origin_partition', 'origin_offset')
            delta_merge(first_copies, action_table(root, 'refined'), origin)
            rejected = first_copies.where(F.col('status') == INVALID).select(
                'run_id', *origin, 'origin_broker_ms', fields.EVENT_ID, 'rejection_reason')
            delta_merge(rejected, action_table(root, 'rejected'), origin)
            if args.fail == 'delta-after-write' and not batch.isEmpty():
                raise RuntimeError('INJECTED_DELTA_AFTER_WRITE')
        finally:
            batch.unpersist(blocking=True)
            release_batch(spark, _batch_id, cache_paths, interval=interval)

    run_query(frame, selected_checkpoint(spark, root, 'delta-checkpoint'), process, args)


def inspect_worker(spark, args, root):
    for name in ('raw', 'refined', 'rejected'):
        path = action_table(root, name)
        if not delta_exists(spark, path):
            continue
        if name == 'raw':
            columns = ('partition', 'offset', 'value')
        elif name == 'refined':
            columns = ('origin_partition', 'origin_offset', 'refined_partition', 'refined_offset', 'status', fields.EVENT_ID)
        else:
            columns = ('origin_partition', 'origin_offset', fields.EVENT_ID, 'rejection_reason')
        data = spark.read.format('delta').load(str(path)).select(*columns).orderBy(*columns[:2])
        for row in data.toLocalIterator():
            print('DATA06_INSPECT ' + json.dumps([name, row.asDict()]), flush=True)
    if args.trace_revisions:
        states = {}
        events = (spark.read.format('delta').load(str(action_table(root, 'refined')))
                  .where("status = 'accepted'").orderBy('refined_partition', 'refined_offset'))
        for row in events.toLocalIterator():
            user = row[fields.USER_ID]
            state = next_user_state(states.get(user, {}), row)
            states[user] = state
            print('DATA06_DELTA_REVISION ' + json.dumps([
                row.refined_partition, row.refined_offset, user, state]), flush=True)


def bundled_worker(spark, args, root):
    workers = {'decision': decision_worker, 'redis': redis_worker, 'delta': delta_worker}
    stop_signal = Event()
    with ThreadPoolExecutor(max_workers=len(workers)) as pool:
        tasks = []
        try:
            for stage, worker in workers.items():
                stage_args = argparse.Namespace(**vars(args))
                stage_args.stage = stage
                stage_args.trigger = args.trigger if stage == 'delta' else '1 second'
                stage_args.stop_signal = stop_signal
                tasks.append(pool.submit(worker, spark.newSession(), stage_args, root))
            done, _ = wait(tasks, return_when=FIRST_EXCEPTION)
            for task in done:
                task.result()
        finally:
            stop_signal.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', required=True, choices=('decision', 'redis', 'delta', 'inspect', 'bundled'))
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--live-action-clock', action='store_true',
                        help='Accept only web/loadtest without a replay ID. Use separate topics and state.')
    parser.add_argument('--judge-run-id')
    parser.add_argument('--feature-version', default='1')
    parser.add_argument('--feature-price-bands', type=Path, help='October price quintile boundaries by category (JSON)')
    parser.add_argument('--feature-dwell-cap-ms', type=int, default=1_800_000)
    parser.add_argument('--topic', required=True)
    parser.add_argument('--refined-topic', required=True)
    parser.add_argument('--kafka', default='kafka:9092')
    parser.add_argument('--redis-url')
    parser.add_argument('--redis-recovery', type=Path)
    parser.add_argument('--prediction-topic', help='Enable the 19-2 Redis List and conversion request publishing')
    parser.add_argument('--prediction-input-calculator', help='Shared ML function as module:function')
    parser.add_argument('--prediction-input-version')
    parser.add_argument('--session-safety-ttl-seconds', type=int)
    parser.add_argument('--replay-prediction-permille', type=int, default=100)
    parser.add_argument('--allowed-lateness-seconds', type=int, default=60)
    parser.add_argument('--batch-size', type=int, default=1000)
    parser.add_argument('--delta-batch-size', type=int, default=os.getenv('DATA06_DELTA_BATCH_SIZE'),
                        help='Combined raw+clean Kafka limit for Delta only; defaults to --batch-size')
    parser.add_argument('--decision-state-store', choices=('spark', 'sqlite'),
                        default=os.environ.get('DATA06_DECISION_STATE_STORE', 'spark'))
    parser.add_argument('--continuous', action='store_true')
    parser.add_argument('--trigger', default=None)
    parser.add_argument('--decision-publisher', choices=('atomic', 'spark', 'driver'),
                        default=os.getenv('DATA06_DECISION_PUBLISHER', 'atomic'),
                        help='Atomic driver publication is the serving default; spark and driver are legacy benchmarks')
    parser.add_argument('--decision-id-retention-seconds', type=int,
                        default=os.getenv('DATA06_DECISION_ID_RETENTION_SECONDS', str(DEFAULT_RETENTION_SECONDS)),
                        help='Event ID retention in replay-clock seconds for Spark decision state')
    parser.add_argument('--replay-speed', type=float, default=os.getenv('DATA06_REPLAY_SPEED'),
                        help='Configured team replay speed to validate before starting the decision worker')
    parser.add_argument('--redis-batch-writes', action='store_true')
    parser.add_argument('--redis-direct', action='store_true', help='Use the local Kafka polling Redis sink')
    parser.add_argument('--redis-direct-offsets', choices=('sqlite', 'kafka'), default='sqlite',
                        help='Use broker-committed offsets for the direct Redis consumer')
    parser.add_argument('--redis-session-timeout-ms', type=int, default=10000,
                        help='Kafka group failure detection timeout for the direct Redis consumer')
    parser.add_argument('--redis-heartbeat-interval-ms', type=int, default=2000,
                        help='Kafka group heartbeat interval for the direct Redis consumer')
    parser.add_argument('--decision-state-partitions', type=int,
                        help='Set shuffle partitions for a fresh Spark decision checkpoint')
    parser.add_argument('--profile-decision-state', action='store_true')
    parser.add_argument('--decision-inline-metadata', action='store_true',
                        help='Validate inside event-owner processing before any state mutation')
    parser.add_argument('--decision-owner-buckets', type=int, default=1024,
                        help='Experimental event-owner grouping; changing it requires a new checkpoint')
    parser.add_argument('--decision-trim-shuffle-payload', action='store_true',
                        help='Drop unused Kafka columns before the stateful shuffles')
    parser.add_argument('--decision-cache-last-order', action='store_true',
                        help='Write the final session order once per key and batch')
    parser.add_argument('--decision-changelog', action='store_true')
    parser.add_argument('--decision-collection', choices=('rows', 'arrow'), default='rows',
                        help='How the Spark decision batch is transferred to the driver')
    parser.add_argument('--fail-decision-after-batch', type=int, default=0)
    parser.add_argument('--benchmark-progress', action='store_true', help='Log committed Kafka positions')
    parser.add_argument('--trace-revisions', action='store_true', help='Trace test states in Redis and from Delta')
    parser.add_argument('--fail', choices=('decision-after-publish', 'decision-partial-publish', 'redis-after-first', 'prediction-before-publish',
                                           'delta-before-write', 'delta-after-write'))
    args = parser.parse_args()
    from session_lifecycle import session_safety_ttl
    try:
        args.session_safety_ttl_seconds = session_safety_ttl(args)
    except ValueError as error:
        parser.error(str(error))
    if any((args.prediction_topic, args.prediction_input_calculator, args.prediction_input_version)) and (
            not all((args.prediction_topic, args.prediction_input_calculator, args.prediction_input_version,
                     args.session_safety_ttl_seconds)) or args.session_safety_ttl_seconds < 1
            or args.stage not in ('redis', 'bundled') or args.prediction_topic in (args.topic, args.refined_topic)
            or args.trace_revisions):
        parser.error('19-2 requires a separate prediction topic, calculator, version and positive safety TTL on Redis')
    if args.session_safety_ttl_seconds is not None and args.session_safety_ttl_seconds < 1:
        parser.error('Session safety TTL must be at least 3600 wall-clock seconds')
    if not 0 <= args.replay_prediction_permille <= 1000:
        parser.error('Replay prediction sampling must be between 0 and 1000 permille')
    if args.live_action_clock and args.decision_state_store != 'spark':
        parser.error('Live action clock requires Spark state')
    if args.decision_state_store not in ('spark', 'sqlite'):
        parser.error('DATA06_DECISION_STATE_STORE must be spark or sqlite')
    if not re.fullmatch(r'[a-z0-9-]+', args.run_id) or args.topic == args.refined_topic:
        parser.error('Use a lowercase run ID and distinct action and refined topics')
    if args.batch_size < 1 or (args.delta_batch_size is not None and args.delta_batch_size < 1) or args.allowed_lateness_seconds < 0:
        parser.error('Batch size must be positive and lateness cannot be negative')
    if args.decision_id_retention_seconds < 1:
        parser.error('Decision ID retention must be positive')
    if (args.stage in ('decision', 'bundled') and args.decision_state_store == 'spark'
            and not args.live_action_clock and args.replay_speed is not None):
        try:
            validate_replay_speed(args.replay_speed, args.decision_id_retention_seconds)
        except ValueError as error:
            parser.error(str(error))
    if args.fail == 'decision-partial-publish' and (
            args.decision_publisher != 'atomic' or args.decision_state_store != 'spark'):
        parser.error('Partial publication injection requires atomic Spark decision publication')
    if not args.feature_version or args.feature_dwell_cap_ms < 1:
        parser.error('Set a feature version and a positive dwell-time cap')
    args.feature_price_bands = (json.loads(args.feature_price_bands.read_text(encoding='utf-8'))
                                if args.feature_price_bands else {})
    if any(len(edges) != 4 or edges != sorted(edges) for edges in args.feature_price_bands.values()):
        parser.error('Each category must have four sorted price boundaries')
    if args.decision_state_partitions is not None and (
            args.decision_state_partitions < 1 or args.stage != 'decision' or args.decision_state_store != 'spark'):
        parser.error('Decision state partitions require the Spark decision stage and a positive count')
    if not 1 <= args.decision_owner_buckets <= 1024:
        parser.error('Decision owner buckets must be between 1 and 1024')
    if (args.profile_decision_state or args.decision_changelog) and (
            args.stage != 'decision' or args.decision_state_store != 'spark'):
        parser.error('Decision profiling and changelog require the Spark decision stage')
    if args.profile_decision_state and not args.benchmark_progress:
        parser.error('Decision profiling requires benchmark progress')
    failure_stages = {'decision-after-publish': 'decision', 'decision-partial-publish': 'decision',
                      'redis-after-first': 'redis', 'prediction-before-publish': 'redis',
                      'delta-before-write': 'delta', 'delta-after-write': 'delta'}
    if args.fail and failure_stages[args.fail] != args.stage:
        parser.error('Injected failure must match the selected stage')
    if args.stage == 'bundled' and not args.continuous:
        parser.error('Bundled workers require --continuous')
    if args.redis_recovery and args.stage != 'redis':
        parser.error('Redis recovery offsets apply only to the Redis worker')
    if args.redis_direct and (args.stage != 'redis' or not args.continuous):
        parser.error('Direct Redis mode requires the continuous Redis worker')
    if args.redis_direct and args.redis_direct_offsets == 'kafka' and not (
            0 < args.redis_heartbeat_interval_ms < args.redis_session_timeout_ms):
        parser.error('Redis consumer heartbeat must be positive and shorter than its session timeout')
    if args.trace_revisions and (args.stage not in ('redis', 'inspect') or args.redis_direct or args.redis_batch_writes):
        parser.error('Revision tracing requires the Spark Redis worker or the Delta inspector')
    args.trigger = args.trigger or ('30 seconds' if args.stage in ('delta', 'bundled') else '1 second')
    root = Path('/state') / 'split' / args.run_id
    root.mkdir(parents=True, exist_ok=True)
    if args.redis_direct:
        from redis_kafka import consume

        consume(args, root, redis_recovery_plan(args))
        return
    event_log_dir = root / 'decision-events' if args.profile_decision_state else None
    spark = spark_session(f'data-06-{args.stage}', event_log_dir=event_log_dir)
    workers = {'decision': decision_worker, 'redis': redis_worker, 'delta': delta_worker,
               'inspect': inspect_worker, 'bundled': bundled_worker}
    try:
        workers[args.stage](spark, args, root)
    finally:
        spark.stop()
