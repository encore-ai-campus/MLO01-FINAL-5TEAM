"""Live web actions only. No SparkSession, polling delay or replay checkpoint."""
import argparse
import hashlib
import json
import math
import os
import time
from contextlib import closing
from datetime import datetime
from types import SimpleNamespace

import refined
from confluent_kafka import Consumer, KafkaError, KafkaException, Producer
from confluent_kafka import TopicPartition as TP
from confluent_kafka.admin import AdminClient, ConfigResource
from delta_contract import batch_replay_time
from live_recovery import ordered_records, restore_state
from replay_policy import DEFAULT_RETENTION_SECONDS
from spark_decision import ActionDecisions, EventOwners, Row, decision_metadata


class Table:
    """Adapter for the existing pure Python state processors. None is a tombstone."""

    def __init__(self, state, changes, scope, name):
        self.data = state.setdefault((scope, name), {})
        self.prefix = (scope, name)
        self.changes = changes

    def getValue(self, key):
        return self.data.get(key)

    def updateValue(self, key, value):
        self.data[key] = value
        self.changes[json.dumps((*self.prefix, key))] = json.dumps(value)

    def removeKey(self, key):
        self.data.pop(key, None)
        self.changes[json.dumps((*self.prefix, key))] = None

    def get(self):
        return self.getValue(())

    def update(self, value):
        self.updateValue((), value)

    def keys(self):
        return self.data.keys()

    def clear(self):
        for key in list(self.data):
            self.removeKey(key)


class Handle:
    def __init__(self, state, changes, scope):
        self.args = (state, changes, scope)

    def getMapState(self, name, *_):
        return Table(*self.args, name)

    getValueState = getMapState


def parse(record, run):
    part, offset = record.partition(), record.offset()
    try:
        wire = json.loads(record.value())
        key = record.key().decode()
        event = {k: wire.get(k) for k in {**refined.EVENT_FIELDS, **refined.ACTION_MESSAGE_FIELDS}}
        if event['schema_version'] == '2':
            event.update(event_time_utc=event['occurred_at'], replay_time_utc=event['replay_clock_at'],
                         produced_at_utc=event['produced_at'])
        event['event_time'] = event['event_time_utc'] or event['event_time']
        for name in ('product_id', 'category_id'):
            value = event[name]
            if value is not None:
                if type(value) not in (str, int) or not -(2**63) <= int(value) < 2**63:
                    raise ValueError(name)
                event[name] = int(value)
        if type(event['sequence']) is not int:
            raise ValueError('sequence')
        if event['price'] is not None:
            event['price'] = float(event['price'])
            if not math.isfinite(event['price']):
                raise ValueError('price')
        stamp = int(datetime.fromisoformat(event['event_time']).timestamp() * 1000)
        group, valid, reason = decision_metadata(event, stamp, key, run, part, offset, wire.keys(), True)
    except (AttributeError, ValueError, TypeError, OverflowError, OSError):
        group, valid, reason = 'invalid', None, 'malformed_payload'
        event, key, stamp = {}, '', None
    return Row(event=event, event_ms=stamp, key=key, partition=part, offset=offset,
               broker_ms=record.timestamp()[1], input_rejection=reason, valid_time_ms=valid,
               decision_group=group, cross_key_duplicate=False)


def judge(row, state, changes, prior, retention):
    owner = EventOwners(retention)
    bucket = hashlib.sha256(str(row.event.get('event_id')).encode()).hexdigest()[:3]
    owner.init(Handle(state, changes, 'owner-' + bucket))
    rows = list(owner.handleInputRows(None, [row], None))
    rule = ActionDecisions(60000, retention)
    rule.init(Handle(state, changes, row.decision_group))
    # Both generators flush buffered state after their final yield.
    timer = SimpleNamespace(getCurrentWatermarkInMs=lambda: prior)
    verdict, = rule.handleInputRows(None, rows, timer)
    return verdict


def validate_topics(config, args):
    admin = AdminClient(config)
    topics = admin.list_topics(timeout=10).topics
    names = (args.topic, args.refined_topic, args.journal)
    if not args.journal.startswith('live-judge-') or not args.run_id.strip():
        raise ValueError('Use a dedicated live-judge-* journal and a non-empty run ID')
    if len(set(names)) != 3 or any(not n or n not in topics or topics[n].error for n in names):
        raise ValueError('Three distinct pre-created topics required')
    count = len(topics[args.topic].partitions)
    if not count or len(topics[args.refined_topic].partitions) != count or len(topics[args.journal].partitions) != 1:
        raise ValueError('Input/output partitions must match and journal must have one partition')
    resource = ConfigResource('TOPIC', args.journal)
    settings = admin.describe_configs([resource])[resource].result(timeout=10)
    if settings['cleanup.policy'].value != 'compact':
        raise ValueError('Journal must be compact-only')
    return count


def check_positions(c, args, ends, batch):
    for i in range(len(ends)):
        low, high = c.get_watermark_offsets(TP(args.topic, i), timeout=10)
        if not low <= ends[str(i)] <= high:
            raise ValueError('Live input gap or truncation, refusing reset')
        _, tail = c.get_watermark_offsets(TP(args.refined_topic, i), timeout=10)
        if batch is None and tail:
            raise ValueError('Existing output requires a verified Spark handoff')


class Owner:
    """Elect one active owner via the journal partition. Kafka fences old producers."""

    def __init__(self, consumer):
        self.consumer = consumer
        self.active = False

    def assigned(self, consumer, partitions):
        if partitions:
            consumer.incremental_assign(partitions)
            consumer.pause(partitions)
            self.active = True

    def revoked(self, consumer, partitions):
        if partitions:
            self.active = False

    def poll(self, seconds=0):
        message = self.consumer.poll(seconds)
        if message is not None and message.error():
            raise KafkaException(message.error())

    def check(self):
        self.poll()
        if not self.active:
            raise RuntimeError('Lost live ownership')


class Reader:
    def __init__(self, source, owner):
        self.source = source
        self.owner = owner

    def poll(self, timeout):
        self.owner.check()
        return self.source.poll(timeout)


def handoff(c, args, count, state, changes, owner):
    """Rebuild only from the stopped, drained Spark writer. Never republish its rows."""
    ends = dict.fromkeys(map(str, range(count)), 0)
    tails = {}
    for i in range(count):
        low, high = c.get_watermark_offsets(TP(args.refined_topic, i), timeout=10)
        _, source_end = c.get_watermark_offsets(TP(args.topic, i), timeout=10)
        if low or high != args.handoff[str(i)] or high != source_end:
            raise ValueError('Spark history truncated or does not match frozen boundary')
        tails[str(i)] = high
    clock = 0
    c.assign([TP(args.refined_topic, i, 0) for i in range(count)])
    rows = ordered_records(Reader(c, owner), ends, args.refined_topic, TP, KafkaError)
    while ends != tails:
        record = next(rows)
        data = json.loads(record.value())
        i = str(record.partition())
        if (data['run_id'] != args.run_id or data['origin_partition'] != record.partition()
                or data['origin_offset'] != ends[i] or ends[i] >= tails[i]):
            raise ValueError('Spark handoff origin mismatch')
        if data['status'] != 'invalid':
            row = parse(record, args.run_id)
            verdict = judge(row, state, changes, clock, args.retention_ms)
            if (verdict.status, verdict.session_id) != (data['status'], data['session_id']):
                raise ValueError('Cannot reproduce prior Spark decision, refusing cutover')
            clock = max(clock, row.valid_time_ms or 0)
        ends[i] += 1
    for i in range(count):
        if c.get_watermark_offsets(TP(args.refined_topic, i), timeout=10)[1] != ends[str(i)]:
            raise ValueError('Spark writer still active')
    return sum(ends.values()), clock, ends


def commit(p, owner, args, changes, cursor, contract, output=None):
    p.begin_transaction()
    if output:
        key, value, part = output
        p.produce(args.refined_topic, partition=part, key=key, value=value)
    for key, value in changes.items():
        p.produce(args.journal, partition=0, key=key, value=value)
    p.produce(args.journal, partition=0, key='contract', value=json.dumps(contract))
    p.produce(args.journal, partition=0, key='cursor', value=json.dumps(cursor))
    owner.check()
    # Never continue with speculative memory on an ambiguous commit.
    p.commit_transaction(30)


def process(c, p, owner, args, count):
    contract = [args.run_id, args.topic, args.refined_topic, count, args.retention_ms, args.judge_run_id]
    state, batch, clock, ends, _ = restore_state(c, args.journal, count, (TP, KafkaError), time,
                                                contract=contract)
    if batch is None and args.handoff:
        changes = {}
        batch, clock, ends = handoff(c, args, count, state, changes, owner)
        check_positions(c, args, ends, batch)
        commit(p, owner, args, changes, [batch, clock, ends], contract)
    check_positions(c, args, ends, batch)
    if batch is None:
        batch = 0
        commit(p, owner, args, {}, [batch, clock, ends], contract)
    c.assign([TP(args.topic, int(i), v) for i, v in ends.items()])
    owner.check()
    print('LIVE_READY', batch, ends, flush=True)
    for record in ordered_records(Reader(c, owner), ends, args.topic, TP, KafkaError):
        changes = {}
        row = parse(record, args.run_id)
        verdict = judge(row, state, changes, clock, args.retention_ms)
        event = json.loads(verdict.event_json)
        batch += 1
        key, value, part, offset = refined.decision_message(
            args, batch, verdict, event, verdict.status, verdict.rejection_reason,
            verdict.session_id, batch_replay_time([(event, verdict.status)]))
        ends[str(part)] = offset + 1
        boundary = {'origin_end_offsets': ends, 'cutoff_ms': clock - 60000}
        output = (key, json.dumps({**json.loads(value), 'session_cleanup_boundary': boundary}), part)
        clock = max(clock, row.valid_time_ms or 0)
        commit(p, owner, args, changes, [batch, clock, ends], contract, output)
        print('LIVE_COMMITTED', batch, part, offset, verdict.status, refined.now_ms(), flush=True)


def run_once(args):
    config = {'bootstrap.servers': args.kafka, 'allow.auto.create.topics': False}
    count = validate_topics(config, args)
    if args.handoff is not None and (not isinstance(args.handoff, dict)
            or set(args.handoff) != set(map(str, range(count)))
            or any(type(v) is not int or v < 0 for v in args.handoff.values()) or not sum(args.handoff.values())):
        raise ValueError('Invalid handoff positions')
    identity = 'live-judge-' + args.topic
    options = {**config, 'enable.auto.commit': False, 'enable.auto.offset.store': False,
               'isolation.level': 'read_committed', 'fetch.wait.max.ms': 20}
    with closing(Consumer({**options, 'group.id': identity, 'auto.offset.reset': 'latest',
                           'partition.assignment.strategy': 'cooperative-sticky',
                           'session.timeout.ms': 10000, 'heartbeat.interval.ms': 2000})) as election:
        owner = Owner(election)
        election.subscribe([args.journal], on_assign=owner.assigned,
                           on_revoke=owner.revoked, on_lost=owner.revoked)
        while not owner.active:
            owner.poll(0.25)
        producer = Producer({'bootstrap.servers': args.kafka, 'transactional.id': identity, 'linger.ms': 0})
        producer.init_transactions(45)
        owner.check()
        with closing(Consumer({**options, 'group.id': identity + '-reader', 'auto.offset.reset': 'error',
                               'enable.partition.eof': True})) as reader:
            process(reader, producer, owner, args, count)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('RUN_ID', 'ACTION_TOPIC', 'REFINED_TOPIC', 'KAFKA_BOOTSTRAP_SERVERS', 'LIVE_STATE_TOPIC'):
        parser.add_argument('--' + name.lower().replace('_', '-'), default=os.getenv(name),
                            required=not os.getenv(name))
    parser.add_argument('--handoff', type=json.loads, help='Frozen Spark origin end offsets as JSON')
    args = parser.parse_args()
    args.topic, args.kafka, args.journal = args.action_topic, args.kafka_bootstrap_servers, args.live_state_topic
    if (args.topic, args.refined_topic) != ('rec_behavior_live', 'rec_behavior_live_clean'):
        parser.error('Only the dedicated live topic pair is supported')
    args.judge_run_id = args.run_id + '-kafka-judge'
    args.retention_ms = int(os.getenv('DATA06_DECISION_ID_RETENTION_SECONDS', DEFAULT_RETENTION_SECONDS)) * 1000
    if args.retention_ms <= 0:
        parser.error('Positive retention required')
    while True:
        try:
            run_once(args)
        except (KafkaException, RuntimeError, TimeoutError) as exc:
            print('LIVE_RESTORE_RETRY', type(exc).__name__, str(exc)[:200], flush=True)
            time.sleep(2)


if __name__ == '__main__':
    main()
