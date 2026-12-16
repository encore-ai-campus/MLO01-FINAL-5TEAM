"""Open worker-local async clients for replay (DB 0) and live features (DB 1)."""

import math
import os
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import urlsplit

from redis.asyncio import ConnectionPool, Redis
from redis.asyncio.connection import parse_url
from redis.asyncio.retry import Retry
from redis.asyncio.sentinel import Sentinel
from redis.backoff import NoBackoff


def _seconds(name, default):
    value = float(os.getenv(name, default))
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f'{name} must be finite and positive')
    return value


@asynccontextmanager
async def feature_clients():
    address = os.environ.get("REC_FEATURE_REDIS_URL")
    endpoints = os.environ.get("REC_FEATURE_SENTINELS")
    if not address and not endpoints:
        yield {}
        return

    options = dict(
        decode_responses=True,
        socket_connect_timeout=_seconds('REC_FEATURE_REDIS_CONNECT_TIMEOUT_S', '1'),
        socket_timeout=_seconds('REC_FEATURE_REDIS_SOCKET_TIMEOUT_S', '1'),
        socket_keepalive=True,
        health_check_interval=_seconds('REC_FEATURE_REDIS_HEALTH_CHECK_INTERVAL_S', '15'),
        retry=Retry(NoBackoff(), 0),
    )
    async with AsyncExitStack() as resources:
        if endpoints:
            nodes = []
            for value in endpoints.split(","):
                endpoint = urlsplit("//" + value.strip())
                if not endpoint.hostname or endpoint.path or endpoint.username or endpoint.query or endpoint.fragment:
                    raise ValueError("Invalid feature Sentinel host and port")
                nodes.append((endpoint.hostname, endpoint.port or 26379))
            master = os.environ.get("REC_FEATURE_MASTER_NAME")
            if not master:
                raise ValueError("REC_FEATURE_MASTER_NAME is required for Sentinel")
            sentinel = Sentinel(nodes, sentinel_kwargs={
                **options, "password": os.getenv("REC_FEATURE_SENTINEL_PASSWORD") or None,
            }, **options, username=os.getenv("REC_FEATURE_REDIS_USER") or None,
                password=os.getenv("REC_FEATURE_REDIS_PASSWORD") or None)
            for node in sentinel.sentinels:
                resources.push_async_callback(node.aclose)
            clients = {db: sentinel.master_for(master, db=db) for db in (0, 1)}
        else:
            # Set the actual pool DB after URL parsing; a /0 in the URL would override a db=1 argument.
            connection = parse_url(address)
            clients = {db: Redis.from_pool(ConnectionPool(**{**connection, **options, "db": db})) for db in (0, 1)}
        for client in clients.values():
            resources.push_async_callback(client.aclose)
        yield clients
