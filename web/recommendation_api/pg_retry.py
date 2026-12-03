"""Retry only complete, idempotent database operations within one request budget."""

import asyncio
from contextlib import asynccontextmanager
import logging

from psycopg import InterfaceError, OperationalError
from psycopg_pool import PoolTimeout


RETRY_DELAYS = (0.2, 0.5, 1.0)
TRANSIENT_STATES = {"25006", "57P01", "57P02", "57P03"}
logger = logging.getLogger("uvicorn.error")


def is_transient(error):
    seen = set()
    transport_error = False
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        state = getattr(error, "sqlstate", None)
        if state:
            # A classified server error takes precedence over its broad DB-API type.
            return state in TRANSIENT_STATES or state.startswith("08")
        transport_error |= isinstance(error, (OperationalError, InterfaceError, PoolTimeout))
        error = error.__cause__
    return transport_error


def request_deadline(request, seconds):
    return getattr(request.state, "started_at", asyncio.get_running_loop().time()) + seconds


@asynccontextmanager
async def database_connection(pool):
    connection = None
    discarded = False
    try:
        async with pool.connection() as connection:
            try:
                yield connection
            except BaseException as error:
                # Read-only sessions still answer health checks. Discard them before
                # returning to the pool so the next lease resolves the write address.
                if is_transient(error) or isinstance(error, asyncio.CancelledError):
                    await connection.close()
                    discarded = True
                raise
    except BaseException as error:
        # Also cover a failure during the pool context's final commit/return.
        if connection is not None and not discarded and (
            is_transient(error) or isinstance(error, asyncio.CancelledError)
        ):
            await connection.close()
        raise


async def retry_database(operation, *, deadline):
    async with asyncio.timeout_at(deadline):
        for attempt in range(len(RETRY_DELAYS) + 1):
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("Database request deadline elapsed")
            try:
                return await operation()
            except Exception as error:
                if not is_transient(error) or attempt == len(RETRY_DELAYS):
                    raise
                logger.warning("postgres retry attempt=%d reason=%s", attempt + 1, type(error).__name__)
                # The surrounding timeout also bounds sleep, pool wait and SQL/commit.
                await asyncio.sleep(RETRY_DELAYS[attempt])
