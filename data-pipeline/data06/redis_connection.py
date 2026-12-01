"""Connect pipeline jobs to the writable Redis primary."""

import os

from redis import Redis
from redis.backoff import ExponentialBackoff
from redis.retry import Retry
from redis.sentinel import Sentinel


def connect_redis(url=None, *, socket_timeout=5, decode_responses=True):
    endpoints = os.getenv('DATA06_REDIS_SENTINELS', '').strip()
    service = os.getenv('DATA06_REDIS_SENTINEL_MASTER', '').strip()
    if not endpoints and not service:
        url = url or os.getenv('DATA06_REDIS_URL') or 'redis://redis:6379/0'
        return Redis.from_url(url, socket_timeout=socket_timeout, decode_responses=decode_responses)
    if not endpoints or not service:
        raise ValueError('Set both DATA06_REDIS_SENTINELS and DATA06_REDIS_SENTINEL_MASTER')

    nodes = []
    for endpoint in endpoints.split(','):
        host, separator, port = endpoint.strip().rpartition(':')
        if not separator or not host or not port.isdecimal() or not 1 <= int(port) <= 65535:
            raise ValueError('Redis Sentinel addresses must be host:port')
        nodes.append((host.removeprefix('[').removesuffix(']'), int(port)))
    db = int(os.getenv('DATA06_REDIS_DB') or '0')
    if db < 0:
        raise ValueError('DATA06_REDIS_DB must be nonnegative')
    sentinel = Sentinel(nodes, sentinel_kwargs={
        'socket_connect_timeout': 0.5, 'socket_timeout': 0.5,
        'username': os.getenv('DATA06_REDIS_SENTINEL_USERNAME'),
        'password': os.getenv('DATA06_REDIS_SENTINEL_PASSWORD'),
    })
    client = sentinel.master_for(
        service, db=db, decode_responses=decode_responses, socket_connect_timeout=1,
        socket_timeout=socket_timeout, check_connection=True,
        username=os.getenv('DATA06_REDIS_USERNAME'), password=os.getenv('DATA06_REDIS_PASSWORD'),
        retry=Retry(ExponentialBackoff(cap=0.5, base=0.1), 20),
    )
    return client
