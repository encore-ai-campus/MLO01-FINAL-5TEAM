"""Publish replay exploration counts only after the bronze writer has committed.

Run alongside bandit_counts.py with BRONZE_TABLE, FEEDBACK_CHECKPOINT,
MODEL_POINTER, KAFKA and DATA06_REDIS_URL set by the deployment.
"""
from datetime import datetime, timezone
import json
import os
import re
import time
import traceback

from bandit_counts import delta_rows, demo_snapshots, replay_key, utc


INTERVAL = 60
WAIT_SECONDS = 38


def log(state, **values):
    print(json.dumps(dict(at=datetime.now(timezone.utc).isoformat(), state=state, **values)), flush=True)


def clock(db):
    run, status, at = db.hmget('rec:clock:current', 'replay_run_id', 'status', 'replay_time_utc')
    if status == 'no_replay':
        return None
    if status not in ('replaying', 'waiting_daily_batch', 'operator_paused') or not run or not at:
        raise ValueError('Invalid replay clock')
    return run, utc(at)


class FeedbackSource:
    def __init__(self, spark, consumer, *, table, checkpoint, pointer, topic='rec_feedback'):
        self.spark = spark
        self.consumer = consumer
        self.table = table
        self.checkpoint = checkpoint.rstrip('/')
        self.pointer = pointer
        self.topic = topic

    def filesystem(self, path):
        target = self.spark._jvm.org.apache.hadoop.fs.Path(path)
        return target.getFileSystem(self.spark._jsc.hadoopConfiguration()), target

    def read(self, path):
        fs, target = self.filesystem(path)
        stream = fs.open(target)
        try:
            return self.spark._jvm.org.apache.commons.io.IOUtils.toString(stream, 'UTF-8')
        finally:
            stream.close()

    def model_id(self):
        model = json.loads(self.read(self.pointer))['rec_model_version']
        if not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', model):
            raise ValueError('Invalid published model')
        return model

    def committed(self):
        # An offset file may exist before its batch is committed.
        fs, path = self.filesystem(self.checkpoint + '/commits')
        names = (entry.getPath().getName() for entry in fs.listStatus(path))
        batch = max((int(name) for name in names if name.isdecimal()), default=None)
        if batch is None:
            # No committed batch yet. Offset files alone cannot authorize a publish.
            return None, {}
        text = self.read(f'{self.checkpoint}/offsets/{batch}')
        offsets = json.loads(text.strip().splitlines()[-1])[self.topic]
        if not isinstance(offsets, dict) or not offsets or any(
                not re.fullmatch(r'0|[1-9][0-9]*', p) or type(n) is not int or n < 0 for p, n in offsets.items()):
            raise ValueError('Invalid checkpoint offsets')
        return batch, {int(p): n for p, n in offsets.items()}

    def end_offsets(self):
        from confluent_kafka import TopicPartition
        meta = self.consumer.list_topics(topic=self.topic, timeout=5).topics[self.topic]
        if meta.error or not meta.partitions or any(p.error for p in meta.partitions.values()):
            raise ValueError('Feedback topic unavailable')
        return {
            p: self.consumer.get_watermark_offsets(
                TopicPartition(self.topic, p), timeout=4, cached=False)[1]
            for p in meta.partitions
        }

    def checked_version(self):
        from delta.tables import DeltaTable
        version = DeltaTable.forPath(self.spark, self.table).history(1).select('version').first()[0]
        if type(version) is not int or version < 0:
            raise ValueError('Invalid Delta version')
        view = self.spark.read.format('delta').option('versionAsOf', version).load(self.table)
        field = view.schema['is_exploration']
        if field.dataType.simpleString() != 'boolean' or not field.nullable:
            raise ValueError('Expected nullable boolean is_exploration')
        return version


def tick(db, source):
    started = time.monotonic()
    active = clock(db)
    model = source.model_id()
    # Capture the boundary once. Later Kafka arrivals belong to another tick.
    end = source.end_offsets()
    if not end or any(type(n) is not int or n < 0 for n in end.values()):
        raise ValueError('Invalid feedback watermarks')
    while True:
        batch, offsets = source.committed()
        if end.keys() == offsets.keys() and all(offsets[p] >= n for p, n in end.items()):
            break
        if active is None or time.monotonic() - started >= WAIT_SECONDS:
            lag = sum(max(0, n - offsets.get(p, 0)) for p, n in end.items())
            log('waiting_for_commit', batch=batch, lag=lag)
            return
        time.sleep(3)

    version = source.checked_version()
    if active is None:
        log('no_replay', batch=batch, version=version, model=model, interval=INTERVAL, write=False)
        return
    run, cutoff = active
    key = replay_key(run, model)

    def fetch():
        rows = delta_rows(source.spark, source.table, version=version, run=run, model=model, cutoff=cutoff)
        return rows, cutoff

    def checked_clock():
        if source.model_id() != model:
            raise ValueError('Published model changed')
        latest = clock(db)
        if not latest or latest[0] != run:
            raise ValueError('Replay run changed')
        return latest[1]

    result = next(demo_snapshots(fetch, db, run=run, model=model, clock=checked_clock, rounds=1))
    log('snapshot', batch=batch, version=version, run=run, model=model, cutoff=cutoff.isoformat(),
        result=result, products=len(json.loads(db.get(key))['items']) if result is not None else None)


def main():
    import redis
    from confluent_kafka import Consumer
    from pyspark.sql import SparkSession

    db = redis.Redis.from_url(os.environ['DATA06_REDIS_URL'], decode_responses=True,
                              socket_timeout=4, socket_connect_timeout=4)
    if db.connection_pool.connection_kwargs.get('db', 0) != 0:
        raise ValueError('Replay requires Redis DB 0')
    consumer = Consumer({'bootstrap.servers': os.environ['KAFKA'], 'group.id': 'exploration-333-monitor',
                         'enable.auto.commit': False, 'allow.auto.create.topics': False})
    spark = (SparkSession.builder.appName('exploration-333').master('local[1]')
             .config('spark.sql.extensions', 'io.delta.sql.DeltaSparkSessionExtension')
             .config('spark.sql.catalog.spark_catalog', 'org.apache.spark.sql.delta.catalog.DeltaCatalog')
             .config('spark.sql.session.timeZone', 'UTC').config('spark.sql.shuffle.partitions', '2')
             .config('spark.databricks.delta.snapshotPartitions', '1').config('spark.ui.enabled', 'false')
             .config('spark.ui.showConsoleProgress', 'false').getOrCreate())
    spark.sparkContext.setLogLevel('ERROR')
    source = FeedbackSource(spark, consumer, table=os.environ['BRONZE_TABLE'],
                            checkpoint=os.environ['FEEDBACK_CHECKPOINT'], pointer=os.environ['MODEL_POINTER'],
                            topic=os.getenv('FEEDBACK_TOPIC', 'rec_feedback'))
    try:
        while True:
            started = time.monotonic()
            log('tick')
            try:
                tick(db, source)
            except Exception as exc:
                frames = traceback.extract_tb(exc.__traceback__)
                log('error', error=type(exc).__name__,
                    lines=[f.lineno for f in frames if f.filename == __file__])
                raise SystemExit(1) from None
            time.sleep(max(0, INTERVAL - (time.monotonic() - started)))
    finally:
        consumer.close()
        spark.stop()
        db.close()


if __name__ == '__main__':
    main()
