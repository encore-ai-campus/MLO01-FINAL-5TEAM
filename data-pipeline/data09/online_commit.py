"""Stage immutable objects and switch online day-close results in Redis."""
import hashlib
import json
import os
from contextlib import closing
from datetime import datetime

import boto3
from redis import Redis

from publish_fallback_popularity import json_bytes, put_immutable, verify_list


COMMIT = """
if redis.call('GET', KEYS[5]) ~= ARGV[3] then
    return redis.error_reply('Day-close publication lock expired')
end
if redis.call('HGET', KEYS[7], 'replay_run_id') ~= ARGV[5]
   or redis.call('HGET', KEYS[7], 'redis_run_id') ~= ARGV[6] then
    return redis.error_reply('Replay Redis readiness changed during staging')
end
local previous = redis.call('HGET', KEYS[1], '_as_of')
if previous and previous >= ARGV[1] then return 0 end
local at = redis.call('HGET', KEYS[3], 'replay_time_utc')
if not at or not redis.call('HGET', KEYS[2], '_generation') then
    return redis.error_reply('Missing replay clock or staged interest')
end
if not redis.acl_check_cmd('HSET', KEYS[2], '_as_of', ARGV[1], '_available_at', at)
   or (previous and not redis.acl_check_cmd('RENAME', KEYS[1], KEYS[4]))
   or not redis.acl_check_cmd('RENAME', KEYS[2], KEYS[1])
   or not redis.acl_check_cmd('PERSIST', KEYS[1])
   or not redis.acl_check_cmd('SET', KEYS[6], ARGV[4]) then
    return redis.error_reply('Redis denies a publication operation')
end
redis.call('HSET', KEYS[2], '_as_of', ARGV[1], '_available_at', at)
if previous then redis.call('RENAME', KEYS[1], KEYS[4]) end
redis.call('RENAME', KEYS[2], KEYS[1])
redis.call('PERSIST', KEYS[1])
redis.call('SET', KEYS[6], ARGV[4])
return 1
"""


def publication_client(spark):
    endpoint = os.environ['FALLBACK_ENDPOINT_URL']
    if os.getenv('BOUNDARY_SPARK_PUBLISHER') != '1':
        return boto3.client('s3', endpoint_url=endpoint)
    config = spark.sparkContext._jsc.hadoopConfiguration()
    if (config.get('fs.s3a.endpoint') or '').rstrip('/') != endpoint.rstrip('/'):
        raise ValueError('Publisher endpoint differs from the configured Spark storage endpoint')

    def credential(alias):
        chars = config.getPassword(alias)
        if chars is None:
            raise ValueError('Spark publication credential alias is missing')
        return ''.join(chars)

    return boto3.client('s3', endpoint_url=endpoint,
                        aws_access_key_id=credential('fs.s3a.access.key'),
                        aws_secret_access_key=credential('fs.s3a.secret.key'))


def publication_rows(spark, uri):
    # Small results per Spark action; avoid retaining an entire toLocalIterator job group.
    frame = spark.read.parquet(uri).repartition(256)
    rdd = frame.rdd
    for partition in range(rdd.getNumPartitions()):
        for row in spark.sparkContext.runJob(rdd, lambda rows: rows, [partition]):
            yield row


def publish_online(job, report, fallback, interest_uri, spark):
    """Expose all three results through the interest pointer and one release document."""
    from online_features.daily_interest import publish
    from redis_recovery_ready import READY_KEY, is_ready

    run = job['run']
    redis_key = f'rec:day-close:{run}:manifest'
    cutoff = datetime.fromisoformat(job['cutoff'])
    bucket = os.environ['FALLBACK_BUCKET']
    with Redis.from_url(os.environ['BOUNDARY_REDIS_URL'], decode_responses=True,
                        socket_connect_timeout=10,
                        socket_timeout=float(os.getenv('BOUNDARY_REDIS_SOCKET_TIMEOUT_SECONDS', '30'))) as client:
        if client.connection_pool.connection_kwargs.get('db', 0) != 0:
            raise ValueError('Online day-close requires replay Redis DB 0')
        # The lock covers the existing interest writer's per-user generation staging.
        with client.lock('rec:day-close:publish-lock', timeout=7200, blocking_timeout=1,
                         thread_local=False) as lock:
            if not is_ready(client, replay_run_id=run):
                raise ValueError('Replay Redis has not completed readiness verification')
            server_id = client.info('server')['run_id']
            prior = client.get(redis_key)
            manifest = json.loads(prior) if prior else {'replay_run_id': run, 'versions': [], 'days': {}}
            if manifest['replay_run_id'] != run:
                raise ValueError('Day-close publication belongs to another replay')
            body = fallback.read_bytes()
            data = verify_list(body)
            version, day = data['list_version'], job['day']
            if data['replay_run_id'] != run or datetime.fromisoformat(data['data_cutoff_at']) != cutoff:
                raise ValueError('Fallback input does not match day-close')
            sha = hashlib.sha256(body).hexdigest()
            report_body = report.read_bytes()
            report_sha = hashlib.sha256(report_body).hexdigest()
            key = f'fallback/{run}/{version}/popular.json'
            report_key = f"day-close/{run}/{day}/r{job['revision']}/quality-{report_sha}.json"
            recorded = manifest['days'].get(day)
            if recorded:
                if recorded['delta_version'] != job['version'] or recorded['fallback_sha256'] != sha:
                    raise ValueError('This day is already published from different inputs')
                return False
            with closing(publication_client(spark)) as s3:
                put_immutable(s3, bucket, key, body, 'application/json')
                put_immutable(s3, bucket, key + '.sha256', sha.encode('ascii'), 'text/plain')
                put_immutable(s3, bucket, report_key, report_body, 'application/json')
            manifest['versions'].append({'list_version': version, 'data_cutoff_at': data['data_cutoff_at'],
                                         'key': key, 'sha256': sha})
            manifest['days'][day] = {'delta_version': job['version'], 'interest': interest_uri,
                                     'quality': {'key': report_key, 'sha256': report_sha},
                                     'fallback_sha256': sha}

            def commit(redis, keys, as_of, available_at):
                return redis.eval(COMMIT, 7, *keys, lock.name, redis_key, READY_KEY, as_of, available_at,
                                  lock.local.token, json_bytes(manifest), run, server_id)

            rows = publication_rows(spark, interest_uri)
            if not publish(client, rows, cutoff=cutoff, definition_version=os.environ['BOUNDARY_INTEREST_VERSION'],
                           run_id=run, selected_storage='compressed', commit=commit):
                raise ValueError('Interest pointer already passed an unpublished day-close cutoff')
            return True
