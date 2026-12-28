"""Fixed operational fields only. Never serialize requests or exception messages."""
from dataclasses import dataclass
from time import perf_counter

from django.db import DatabaseError, InterfaceError
from redis.exceptions import RedisError


def reason_for(exc):
    if isinstance(exc, RedisError) or isinstance(exc.__cause__, RedisError):
        return "redis"
    if isinstance(exc, (DatabaseError, InterfaceError)):
        return "database"
    if isinstance(exc, FileNotFoundError):
        return "configuration"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, ValueError):
        return "invalid_response"
    return "upstream"


@dataclass(frozen=True)
class Failure:
    kind: str
    status: int
    request_id: object
    started: float

    def log(self, logger, stage, exc, **details):
        acknowledged = details.get("acknowledged")
        logger.warning(
            "operation_failed status=%s kind=%s stage=%s reason=%s error=%s request_id=%s "
            "elapsed_ms=%d service=store checkout_id=%s acknowledged=%s total=%s upstream_status=%s",
            self.status, self.kind, stage, details.get("reason") or reason_for(exc), type(exc).__name__,
            self.request_id, round((perf_counter() - self.started) * 1000), details.get("checkout_id", "-"),
            "-" if acknowledged is None else acknowledged, details.get("total", "-"), details.get("upstream", "-"),
        )
