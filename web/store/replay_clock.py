"""화면과 행동 접수가 한 요청에서 같은 실행과 시각을 사용하도록 한다."""

import os
from time import monotonic
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from redis.exceptions import ConnectionError as RedisConnectionError, RedisError, TimeoutError as RedisTimeoutError

from .projection import redis_client


CURRENT_CLOCK_KEY = "rec:clock:current"
READ_CLOCK = """
local observed_at = redis.call('TIME')
return {observed_at, redis.call('HGETALL', KEYS[1])}
"""


class ReplayClockUnavailable(Exception):
    def __init__(self, *args, failure_reason=None):
        super().__init__(*args)
        self.failure_reason = failure_reason


@dataclass(frozen=True)
class ReplayClock:
    status: str
    run_id: str | None
    at: datetime
    observed_at: datetime | None = None

    @property
    def scope_observed_at(self) -> str | None:
        if self.observed_at is None:
            return None
        return self.observed_at.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")

    @property
    def behavior_topic(self) -> str:
        if self.status == "waiting_daily_batch":
            raise ReplayClockUnavailable("일 배치 대기 중에는 새 행동을 접수하지 않습니다.")
        return "rec_behavior_live" if self.status == "no_replay" else "rec_behavior"

    @property
    def feedback_topic(self) -> str:
        if self.status == "waiting_daily_batch":
            raise ReplayClockUnavailable("일 배치 대기 중에는 노출·클릭 로그를 접수하지 않습니다.")
        return "rec_feedback"


def _read_current_clock(client) -> ReplayClock:
    try:
        store = client if client is not None else redis_client()
        # One read-only command orders the snapshot at Redis, including an empty/no-replay clock.
        # Web-server clocks and the replayer's simulated time cannot order delayed HTML responses.
        snapshot = store.eval(READ_CLOCK, 1, CURRENT_CLOCK_KEY)
        if not isinstance(snapshot, (list, tuple)) or len(snapshot) != 2:
            raise ValueError("Invalid replay clock snapshot")
        stamp, values = snapshot
        if (not isinstance(stamp, (list, tuple)) or len(stamp) != 2
                or not isinstance(values, (list, tuple)) or len(values) % 2):
            raise ValueError("Invalid replay clock snapshot")
        micros = int(stamp[1])
        if not 0 <= micros < 1_000_000:
            raise ValueError("Invalid replay clock observation time")
        observed_at = datetime.fromtimestamp(int(stamp[0]), timezone.utc).replace(microsecond=micros)
        fields = dict(zip(values[::2], values[1::2]))
    except (RedisError, UnicodeError, ValueError, TypeError, OverflowError, OSError) as exc:
        reason = "redis_timeout" if isinstance(exc, RedisTimeoutError) else None
        raise ReplayClockUnavailable("현재 재생 상태를 읽을 수 없습니다.", failure_reason=reason) from exc

    # Select the screen traffic clock independently from the background replayer.
    # Default keeps the existing simulation behavior for unchanged deployments.
    scope = os.environ.get("SCREEN_BEHAVIOR_SCOPE", "auto")
    if scope not in {"auto", "live"}:
        raise ReplayClockUnavailable("화면 행동 모드 설정이 올바르지 않습니다.")
    if scope == "live":
        return ReplayClock("no_replay", None, observed_at, observed_at)

    status = fields.get("status")
    if not fields or status == "no_replay":
        return ReplayClock("no_replay", None, datetime.now(timezone.utc), observed_at)

    run_id = fields.get("replay_run_id")
    if status not in {"replaying", "operator_paused", "waiting_daily_batch"} or not run_id:
        raise ReplayClockUnavailable("재생 상태 또는 실행 ID가 올바르지 않습니다.")
    try:
        at = datetime.fromisoformat(fields["replay_time_utc"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ReplayClockUnavailable("재생 시각을 해석할 수 없습니다.") from exc
    if at.utcoffset() != timedelta(0):
        raise ReplayClockUnavailable("재생 시각에 UTC 시간대가 필요합니다.")
    return ReplayClock(status, run_id, at, observed_at)


def transient_redis(error):
    # Authentication and capacity errors subclass ConnectionError.
    return type(error) in (RedisConnectionError, RedisTimeoutError)


def _read_with_retry(client, retry_until):
    try:
        return _read_current_clock(client)
    except ReplayClockUnavailable as error:
        if retry_until is None or not transient_redis(error.__cause__) or monotonic() >= retry_until:
            raise
        return _read_current_clock(client)


def read_clock(request, *, client=None, retry_until=None) -> ReplayClock:
    """같은 요청의 모든 소비자에게 최초의 시계 값이나 읽기 실패를 돌려준다."""
    if not hasattr(request, "_store_replay_clock"):
        try:
            request._store_replay_clock = _read_with_retry(client, retry_until)
        except ReplayClockUnavailable as exc:
            request._store_replay_clock = None
            request._store_replay_clock_failure = exc
            raise
    if request._store_replay_clock is None:
        original = getattr(request, "_store_replay_clock_failure", None)
        raise ReplayClockUnavailable(
            "이 요청에서 재생 상태를 읽을 수 없습니다.",
            failure_reason=getattr(original, "failure_reason", None),
        ) from original
    return request._store_replay_clock
