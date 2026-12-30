"""Retry complete, idempotent DB operations after a primary switch."""
import logging
from time import monotonic, sleep

from django.conf import settings
from django.db import DatabaseError, InterfaceError, OperationalError, connection, transaction
from psycopg import InterfaceError as PsycopgInterfaceError, OperationalError as PsycopgOperationalError


logger = logging.getLogger(__name__)
RETRY_DELAYS = (0.2, 0.5, 1.0)
TRANSIENT_STATES = {"25006", "57P01", "57P02", "57P03"}


def is_transient(error):
    """SQLSTATE takes precedence over broad DB-API error classes."""
    current, seen, errors = error, set(), []
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        errors.append(current)
        state = getattr(current, "sqlstate", None) or getattr(current, "pgcode", None)
        if state:
            return state in TRANSIENT_STATES or state.startswith("08")
        current = current.__cause__
    return any(isinstance(item, (OperationalError, InterfaceError,
                                PsycopgOperationalError, PsycopgInterfaceError)) for item in errors)


def remaining_seconds(deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise OperationalError("Database retry deadline elapsed")
    return remaining


def run_db_retry(operation, *, deadline=None, retry_delays=None):
    """The callback must finish its transaction before returning or raising.

    Never replay inside a caller-owned transaction. A fresh attempt must read
    the original event ID again, including after an ambiguous COMMIT result.
    The caller's shorter deadline bounds retries and SQL statement timeouts.
    Blocking libpq connect/COMMIT I/O has its own timeout; purchase requests
    additionally bound HTTP waiting in their existing worker executor.
    """
    if connection.in_atomic_block:
        return operation()
    limit = monotonic() + settings.POSTGRES_RETRY_TIMEOUT_S
    deadline = limit if deadline is None else min(deadline, limit)

    def bounded(execute, sql, params, many, context):
        if sql.startswith(("SAVEPOINT ", "RELEASE SAVEPOINT ", "ROLLBACK TO SAVEPOINT ")):
            return execute(sql, params, many, context)
        milliseconds = max(1, int(remaining_seconds(deadline) * 1000))
        # The timeout is transaction-local, so it cannot leak to a later request.
        with transaction.atomic(savepoint=False):
            execute("SELECT set_config('statement_timeout', %s, true)",
                    [f"{milliseconds}ms"], False, context)
            return execute(sql, params, many, context)

    delays = RETRY_DELAYS if retry_delays is None else retry_delays
    for attempt in range(len(delays) + 1):
        remaining_seconds(deadline)
        try:
            with connection.execute_wrapper(bounded):
                return operation()
        except (DatabaseError, InterfaceError, PsycopgOperationalError, PsycopgInterfaceError) as error:
            if not is_transient(error):
                raise
            # A demoted primary can still answer SELECT 1. Discard its socket too.
            connection.close()
            if attempt == len(delays):
                raise
            remaining = deadline - monotonic()
            delay = delays[attempt]
            if remaining <= delay:
                raise
            logger.warning("database_retry operation=%s attempt=%s error=%s",
                           getattr(operation, "__name__", "operation"), attempt + 1,
                           type(error).__name__)
            sleep(delay)
