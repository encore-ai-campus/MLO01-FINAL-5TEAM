"""Replay-only Redis startup resilience; never changes source/Kafka positions."""
import os
import time
from redis.exceptions import ConnectionError, TimeoutError, AuthenticationError
from redis.retry import Retry
from redis.backoff import NoBackoff
from data06.redis_connection import connect_redis

def settings():
    timeout=float(os.getenv('REPLAY_REDIS_SOCKET_TIMEOUT_SECONDS','30'))
    connect=float(os.getenv('REPLAY_REDIS_CONNECT_TIMEOUT_SECONDS','10'))
    attempts=int(os.getenv('REPLAY_REDIS_STARTUP_ATTEMPTS','3'))
    if not 0<connect<=timeout<=60 or not 1<=attempts<=6:
        raise ValueError('Invalid replay Redis connection budget')
    return timeout,connect,attempts

def clock_client(url, *, sleep=time.sleep, log=lambda value:print(value,flush=True)):
    timeout,connect,attempts=settings()
    for attempt in range(attempts):
        client=connect_redis(url,db=0,decode_responses=True,socket_timeout=timeout)
        # Configure before the first connection. Do not blindly retry a pipeline
        # containing a non-idempotent queue operation after an ambiguous reply.
        client.connection_pool.connection_kwargs.update(socket_connect_timeout=connect,
            socket_keepalive=True, retry=Retry(NoBackoff(),0),retry_on_error=[])
        try:
            client.ping()  # Include AUTH/SELECT in the bounded startup retry.
            return client
        except AuthenticationError:
            client.close()
            raise
        except (ConnectionError,TimeoutError):
            client.close()
            log({'stage':'replay_redis_connect_retry','attempt':attempt+1,
                 'attempts':attempts,'socket_timeout_seconds':timeout})
            if attempt+1==attempts:raise
            sleep(min(2,attempt+1))

def clock_lease_seconds():
    timeout,connect,_=settings()
    lease=int(os.getenv('REPLAY_REDIS_CLOCK_LEASE_SECONDS','300'))
    # Renew before operator polling. Five control/clock commands must fit within
    # the lease even when each command uses its full connection/read deadline.
    if lease<6*(timeout+connect):raise ValueError('Replay clock lease is shorter than the Redis command budget')
    return lease
