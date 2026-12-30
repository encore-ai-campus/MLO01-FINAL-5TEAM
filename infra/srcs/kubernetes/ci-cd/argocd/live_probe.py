"""Read committed Kafka journal metadata only. Never join or advance the writer group."""
from contextlib import closing
import hashlib
import json
import os
import sys
import time


def journal_records(client, journal, kafka):
    tp = kafka.TopicPartition(journal, 0)
    low, high = client.get_watermark_offsets(tp, timeout=5)
    client.assign([kafka.TopicPartition(journal, 0, low)])
    result = {}
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        msg = client.poll(1)
        if msg is None:
            continue
        if msg.error():
            if msg.error().code() == kafka.KafkaError._PARTITION_EOF and msg.offset() == high:
                return result
            raise ValueError('Unstable journal')
        if msg.key() in (b'contract', b'cursor'):
            result[msg.key()] = json.loads(msg.value())
    raise ValueError('Incomplete journal')


def owner(admin, topic, journal):
    group = 'live-judge-' + topic
    info = admin.describe_consumer_groups([group], request_timeout=5)[group].result(timeout=6)
    member, = info.members
    part, = member.assignment.topic_partitions
    if info.state.name != 'STABLE' or (part.topic, part.partition) != (journal, 0):
        raise ValueError('Missing journal owner')
    return member.host.lstrip('/')


def inspect():
    import confluent_kafka as kafka
    from confluent_kafka.admin import AdminClient, ConfigResource
    brokers = os.environ['KAFKA_BOOTSTRAP_SERVERS']
    journal = os.environ['LIVE_STATE_TOPIC']
    topic = os.environ['ACTION_TOPIC']
    output = os.environ['REFINED_TOPIC']
    config = {'bootstrap.servers': brokers, 'allow.auto.create.topics': False}
    admin = AdminClient(config)
    topics = admin.list_topics(timeout=5).topics
    count = len(topics[topic].partitions)
    resource = ConfigResource('TOPIC', journal)
    settings = admin.describe_configs([resource])[resource].result(timeout=6)
    partition = topics[journal].partitions[0]
    if (not count or len(topics[output].partitions) != count or len(topics[journal].partitions) != 1
            or len(partition.replicas) < 3 or len(partition.isrs) < 2
            or int(settings['min.insync.replicas'].value) < 2
            or len(partition.isrs) < int(settings['min.insync.replicas'].value)
            or settings['cleanup.policy'].value != 'compact'):
        raise ValueError('Unexpected live topology')
    host = owner(admin, topic, journal)
    opts = {'group.id': 'cd-live-inspection', 'enable.auto.commit': False, 'auto.offset.reset': 'error',
            'enable.auto.offset.store': False, 'isolation.level': 'read_committed', 'enable.partition.eof': True}
    with closing(kafka.Consumer({**config, **opts})) as client:
        rows = journal_records(client, journal, kafka)
        bounds = [client.get_watermark_offsets(kafka.TopicPartition(topic, i), timeout=5) for i in range(count)]
    if host != owner(admin, topic, journal):
        raise ValueError('Journal owner changed')
    return dict(contract=rows[b'contract'], cursor=rows[b'cursor'], bounds=bounds, owner=host,
                broker=hashlib.sha256(brokers.encode()).hexdigest(), journal=journal,
                run=os.environ['RUN_ID'], topic=topic, output=output)


if __name__ == '__main__':
    if sys.argv[1:] != ['live-decision']:
        sys.exit(2)
    print(json.dumps(inspect()))
