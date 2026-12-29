"""Destructive fault injection ONLY inside an empty disposable Docker network."""
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import redis
from confluent_kafka import Consumer, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic

BROKER = 'judge359-broker:9092'
SOURCE = 'rec_behavior_live'
DEST = SOURCE + '_clean'
JOURNAL = 'live-judge-359-state'
CONFIG = {'bootstrap.servers': BROKER}
RUN = 'judge359'
WORKER = '/opt/data06/live_decision.py'
FAULT = """
import os
import live_decision as live
base = live.Producer
class Crash(base):
    def commit_transaction(self, timeout):
        self.flush(10)
        if getattr(self, 'output', False):
            os._exit(75)
        return super().commit_transaction(timeout)
    def produce(self, topic, **options):
        if topic == os.environ['REFINED_TOPIC']:
            self.output = True
        return super().produce(topic, **options)
live.Producer = Crash
live.main()
"""


def wait_until(condition, timeout=50):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError('Local smoke timeout')
        time.sleep(.1)


def event(i, session=1):
    stamp = datetime.now(UTC).isoformat()
    return {'schema_version': '2', 'source': 'web', 'replay_run_id': None, 'event_id': f'web:00000000-0000-4000-8000-{i:012}',
                'raw_session_id': f'web-11111111-0000-4000-8000-{session:012}', 'occurred_at': stamp,
                'replay_clock_at': stamp, 'produced_at': stamp, 'sequence': i, 'user_id': None, 'product_id': '1004741',
                'category_id': '1', 'price': 5.0, 'event_type': 'view'}


def main():
    db = redis.Redis(host='judge359-redis', db=1, decode_responses=True)
    admin = AdminClient(CONFIG)
    if db.dbsize() or set(admin.list_topics(timeout=10).topics).intersection((SOURCE, DEST, JOURNAL)):
        raise ValueError('Empty isolated services required')
    for future in admin.create_topics([NewTopic(SOURCE, 2, 1), NewTopic(DEST, 2, 1),
                                       NewTopic(JOURNAL, 1, 1, config={'cleanup.policy': 'compact'})]).values():
        future.result(timeout=15)
    db.hset('rec:redis:recovered', mapping={'redis_run_id': db.info('server')['run_id'], 'replay_run_id': '',
                                            'checked_at': datetime.now(UTC).isoformat()})
    env = dict(os.environ, RUN_ID=RUN, ACTION_TOPIC=SOURCE, REFINED_TOPIC=DEST,
               KAFKA_BOOTSTRAP_SERVERS=BROKER, LIVE_STATE_TOPIC=JOURNAL)
    prod = Producer(CONFIG)
    processes = []

    def launch(name, *cmd):
        with Path('/tmp/' + name).open('w') as log:
            child = subprocess.Popen([sys.executable, '-u', *cmd], env=env, stdout=log, stderr=subprocess.STDOUT)
        processes.append(child)
        return child

    def send(payload, part):
        prod.produce(SOURCE, key=payload['raw_session_id'], value=json.dumps(payload), partition=part)
        assert prod.flush(10) == 0

    try:
        launch('sink', '/opt/data06/stream.py', '--stage', 'redis', '--continuous', '--redis-direct',
               '--redis-direct-offsets', 'kafka', '--kafka', BROKER, '--run-id', RUN, '--topic', SOURCE,
               '--refined-topic', DEST, '--benchmark-progress', '--live-action-clock', '--batch-size', '100',
               '--redis-url', 'redis://judge359-redis:6379/1')
        first = launch('first', '-c', FAULT)
        wait_until(lambda: 'LIVE_READY' in Path('/tmp/first').read_text())
        standby = launch('standby', WORKER)
        time.sleep(4)
        a = event(1)
        send(a, 0)
        assert first.wait(timeout=20) == 75
        wait_until(lambda: 'LIVE_COMMITTED 1 ' in Path('/tmp/standby').read_text())
        send(a, 0)
        send(dict(a, raw_session_id=event(1, 2)['raw_session_id']), 1)
        wait_until(lambda: 'LIVE_COMMITTED 3 ' in Path('/tmp/standby').read_text())
        standby.kill()
        standby.wait(timeout=5)
        launch('restart', WORKER)
        send(event(2), 0)
        wait_until(lambda: 'LIVE_COMMITTED 4 ' in Path('/tmp/restart').read_text())
        wait_until(lambda: Path('/tmp/sink').read_text().count('DATA06_LATENCY ') == 2)
        c = Consumer({**CONFIG, 'group.id': 'proof', 'enable.auto.commit': False,
                      'isolation.level': 'read_committed'})
        c.assign([TopicPartition(DEST, i, 0) for i in range(2)])
        outputs = [json.loads(m.value()) for m in c.consume(10, timeout=4)]
        c.close()
        assert sorted((m['origin_partition'], m['origin_offset'], m['status']) for m in outputs) == [
            (0, 0, 'accepted'), (0, 1, 'duplicate'), (0, 2, 'accepted'), (1, 0, 'duplicate')]
        assert {m['session_id'] for m in outputs if m['status'] == 'accepted'} == {a['event_id']}
        key = 'rec:feat:session:' + a['event_id'] + ':events'
        assert sorted(json.loads(v)['sequence'] for v in db.lrange(key, 0, -1)) == [1, 2]
        print('PASS: failover, restart, four unique origins, two accepted, two duplicates, two Redis acknowledgments')
        if '--steady' in sys.argv:
            start = time.monotonic()
            for i in range(180):
                time.sleep(max(0, start + i * 1.25 - time.monotonic()))
                send(event(i + 3, i + 3), i % 2)
            wait_until(lambda: Path('/tmp/sink').read_text().count('DATA06_LATENCY ') >= 182)
            points = [json.loads(line.split(' ', 1)[1]) for line in Path('/tmp/sink').read_text().splitlines()
                      if line.startswith('DATA06_LATENCY ')][2:]
            delays = sorted(p[-1] - p[0] for p in points)
            stored = [json.loads(v)['sequence'] for k in db.scan_iter('rec:feat:session:*:events')
                      for v in db.lrange(k, 0, -1)]
            assert sorted(stored) == list(range(1, 183)) and len(delays) == 180
            print('steady 180 Kafka to Redis p95/p99/max ms', delays[170], delays[178], delays[-1])
    finally:
        for child in processes:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
        for name in ('first', 'standby', 'restart', 'sink'):
            path = Path('/tmp/' + name)
            if path.exists():
                print(name, path.read_text()[-900:])


if __name__ == '__main__':
    main()
