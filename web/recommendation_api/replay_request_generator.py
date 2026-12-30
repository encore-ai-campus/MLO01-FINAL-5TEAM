"""Generate #185 replay recommendation requests from clean replay view events."""

import argparse
import asyncio
from collections import Counter
from collections.abc import Callable
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import logging
import os
from pathlib import Path
import re
import signal
from time import monotonic
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from feature_store import feature_clients
from online_features import OnlineFeatureReadError, is_action_applied, read_current_session


logger = logging.getLogger("replay_request_generator")
DEFAULT_PERMILLE = 100
DEFAULT_API_TIMEOUT_S = 5.5
DEFAULT_REDIS_WAIT_TIMEOUT_S = 2.0
DEFAULT_REDIS_POLL_INTERVAL_S = 0.02
DEFAULT_MAX_CONCURRENCY = 16
DEFAULT_DRAIN_TIMEOUT_S = 30.0
FORBIDDEN_FEEDBACK_TOPIC = "rec_feedback"
INTERACTIVE_SOURCES = frozenset({"web", "loadtest", "test"})
DECIMAL_USER_ID = re.compile(r"[0-9]+")


def _parse_utc(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    else:
        raise ValueError("Expected an ISO-8601 timestamp with timezone")
    if parsed.utcoffset() is None:
        raise ValueError("Expected a timezone-aware timestamp")
    return parsed.astimezone(timezone.utc)


def _utc_timestamp(value: Any) -> str:
    parsed = _parse_utc(value)
    # Keep the existing millisecond format whenever it represents the instant exactly.
    precision = "microseconds" if parsed.microsecond % 1000 else "milliseconds"
    return parsed.isoformat(timespec=precision).replace("+00:00", "Z")


def _positive_int(value: Any, *, field_name: str) -> int:
    if type(value) is bool:
        raise ValueError(f"Invalid {field_name}: boolean not allowed")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal():
        number = int(value)
    else:
        raise ValueError(f"Invalid {field_name}: expected positive integer")
    if not 1 <= number < 2**63:
        raise ValueError(f"Invalid {field_name}: out of range")
    return number


def _nonneg_int(value: Any, *, field_name: str, limit: int) -> int:
    if type(value) is bool:
        raise ValueError(f"Invalid {field_name}: boolean not allowed")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal():
        number = int(value)
    else:
        raise ValueError(f"Invalid {field_name}: expected unsigned integer")
    if not 0 <= number <= limit:
        raise ValueError(f"Invalid {field_name}: out of range")
    return number


def normalize_user_id(user_id: Any) -> str:
    """Validate and normalize a numeric replay user ID as an ASCII decimal string."""
    if type(user_id) is bool:
        raise ValueError("User ID cannot be a boolean")
    if isinstance(user_id, int):
        if user_id < 0:
            raise ValueError("User ID must be nonnegative")
        return str(user_id)
    if isinstance(user_id, str) and DECIMAL_USER_ID.fullmatch(user_id):
        return user_id
    raise ValueError(f"Expected a numeric replay user_id, got {user_id!r}")


def replay_sample_user(user_id: Any, permille: int = DEFAULT_PERMILLE) -> bool:
    """Select users using the same UTF-8 SHA-256 prefix bucket rule as conversion sampling."""
    if type(permille) is not int or not 0 <= permille <= 1000:
        raise ValueError("permille must be an integer between 0 and 1000")
    uid = normalize_user_id(user_id)
    digest = hashlib.sha256(uid.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % 1000 < permille


@dataclass(frozen=True)
class CleanViewEvent:
    """Normalized clean replay view event eligible for recommendation generation."""

    replay_run_id: str
    event_id: str
    user_id: str
    product_id: int
    occurred_at: str
    replay_clock_at: str
    behavior_partition: int
    behavior_offset: int


def parse_clean_event(raw: dict[str, Any], *, expected_run_id: str) -> CleanViewEvent | None:
    """Parse v1/v2 clean topic records and keep only passed replay view events for expected_run_id."""
    if not isinstance(raw, dict):
        return None
    source = raw.get("source")
    if source in INTERACTIVE_SOURCES:
        return None
    run_id = raw.get("replay_run_id") or raw.get("run_id")
    if not isinstance(run_id, str) or run_id != expected_run_id:
        return None

    judge_result = raw.get("judge_result")
    status = raw.get("status")
    if judge_result is not None:
        if judge_result != "passed":
            return None
    elif status != "accepted":
        return None

    if raw.get("event_type") != "view":
        return None

    event_id = raw.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        return None
    raw_user = raw.get("user_id")
    if raw_user is None:
        return None
    try:
        user_id = normalize_user_id(raw_user)
        product_id = _positive_int(raw.get("product_id"), field_name="product_id")
        raw_part = raw.get("behavior_partition")
        if raw_part is None:
            raw_part = raw.get("origin_partition")
        raw_offset = raw.get("behavior_offset")
        if raw_offset is None:
            raw_offset = raw.get("origin_offset")
        partition = _nonneg_int(raw_part, field_name="behavior_partition", limit=2**31 - 1)
        offset = _nonneg_int(raw_offset, field_name="behavior_offset", limit=2**63 - 1)
        raw_occurred = raw.get("occurred_at") or raw.get("event_time") or raw.get("event_time_utc")
        occurred_at = _utc_timestamp(raw_occurred)
        raw_clock = raw.get("replay_clock_at") or raw.get("replay_time_utc") or raw_occurred
        replay_clock_at = _utc_timestamp(raw_clock)
    except ValueError:
        return None

    return CleanViewEvent(
        replay_run_id=run_id,
        event_id=event_id,
        user_id=user_id,
        product_id=product_id,
        occurred_at=occurred_at,
        replay_clock_at=replay_clock_at,
        behavior_partition=partition,
        behavior_offset=offset,
    )


async def wait_for_redis_application(
    redis_client: Any,
    event: CleanViewEvent,
    *,
    timeout_s: float = DEFAULT_REDIS_WAIT_TIMEOUT_S,
    poll_interval_s: float = DEFAULT_REDIS_POLL_INTERVAL_S,
) -> str:
    """Poll the official online_features reader until event's Kafka offset is applied in Redis."""
    if redis_client is None:
        return "skipped"
    target_position = {
        "run_id": event.replay_run_id,
        "partition": event.behavior_partition,
        "offset": event.behavior_offset,
    }
    deadline = monotonic() + timeout_s
    while True:
        try:
            current = await read_current_session(
                redis_client, event.user_id, replay_run_id=event.replay_run_id,
            )
        except (OnlineFeatureReadError, ValueError, OSError):
            return "error"
        if current and is_action_applied(current.get("processed_position"), target_position):
            return "applied"
        remaining = deadline - monotonic()
        if remaining <= 0:
            return "timeout"
        await asyncio.sleep(min(poll_interval_s, remaining))


async def resolve_replay_at(redis_client: Any, event: CleanViewEvent) -> str:
    """Fix the request replay_at using max(event occurred_at, clock replay_time_utc) to prevent future available_at."""
    best = _parse_utc(event.replay_clock_at)
    occurred = _parse_utc(event.occurred_at)
    if occurred > best:
        best = occurred
    if redis_client is not None:
        try:
            clock_raw = await redis_client.hget(f"rec:clock:{event.replay_run_id}", "replay_time_utc")
            if clock_raw:
                clock_dt = _parse_utc(clock_raw)
                if clock_dt > best:
                    best = clock_dt
        except Exception:
            pass
    return _utc_timestamp(best)


class RecommendationApiClient:
    """HTTP client calling POST /internal/recommendations using the standard library."""

    def __init__(self, api_url: str, token: str, *, timeout_s: float = DEFAULT_API_TIMEOUT_S):
        parsed = urlsplit(api_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid recommendation API URL: {api_url!r}")
        if not token or not token.strip():
            raise ValueError("Recommendation API bearer token must not be empty")
        self.scheme = parsed.scheme
        self.host = parsed.hostname
        self.port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self.path = parsed.path or "/internal/recommendations"
        if parsed.query:
            self.path = f"{self.path}?{parsed.query}"
        self._auth_header = f"Bearer {token.strip()}"
        self.timeout_s = timeout_s

    def _post_sync(self, request_id: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any] | None, str | None]:
        body = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
        headers = {
            "Authorization": self._auth_header,
            "Content-Type": "application/json",
            "X-Request-ID": request_id,
        }
        conn_cls = HTTPSConnection if self.scheme == "https" else HTTPConnection
        try:
            with closing(conn_cls(self.host, self.port, timeout=self.timeout_s)) as conn:
                conn.request("POST", self.path, body=body, headers=headers)
                response = conn.getresponse()
                raw = response.read()
                if not raw:
                    return response.status, None, f"http_{response.status}_empty_body"
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    return response.status, None, f"invalid_json:{type(exc).__name__}"
                if not isinstance(parsed, dict):
                    return response.status, None, "non_object_response"
                if response.status != 200:
                    return response.status, parsed, f"http_{response.status}"
                return 200, parsed, None
        except (OSError, HTTPException, TimeoutError) as exc:
            return 0, None, f"{type(exc).__name__}"

    async def recommend(
        self, request_id: str, payload: dict[str, Any],
    ) -> tuple[int, dict[str, Any] | None, str | None]:
        return await asyncio.to_thread(self._post_sync, request_id, payload)


def build_recommendation_record(
    event: CleanViewEvent,
    *,
    request_id: str,
    replay_at: str,
    redis_wait_status: str,
    http_status: int,
    response_body: dict[str, Any] | None,
    error: str | None,
    elapsed_ms: float,
) -> dict[str, Any]:
    """Assemble one replay recommendation evaluation record separate from screen impression logs."""
    body = response_body if isinstance(response_body, dict) else {}
    feature_record = body.get("feature_record")
    record_map = feature_record if isinstance(feature_record, dict) else {}
    session_meta = record_map.get("session") if isinstance(record_map.get("session"), dict) else body.get("session")
    session_meta = session_meta if isinstance(session_meta, dict) else {}
    recent_interest = record_map.get("recent_interest") if isinstance(record_map.get("recent_interest"), dict) else {}
    user_batch = record_map.get("user_batch") if isinstance(record_map.get("user_batch"), dict) else {}
    today_interest = record_map.get("today_interest") if isinstance(record_map.get("today_interest"), dict) else {}

    is_fallback = body.get("is_fallback") if isinstance(body.get("is_fallback"), bool) else None
    if error is not None or http_status != 200:
        status = "error"
    elif is_fallback:
        status = "fallback"
    else:
        status = "ok"

    return {
        "schema_version": "1",
        "record_type": "replay_recommendation",
        "request_id": body.get("request_id") or request_id,
        "source": "replay",
        "replay_run_id": event.replay_run_id,
        "replay_at": replay_at,
        "occurred_at": event.occurred_at,
        "produced_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "event_id": event.event_id,
        "user_id": event.user_id,
        "session_id": body.get("session_id"),
        "product_id": str(event.product_id),
        "behavior_partition": event.behavior_partition,
        "behavior_offset": event.behavior_offset,
        "redis_wait_status": redis_wait_status,
        "http_status": http_status,
        "status": status,
        "is_fallback": is_fallback,
        "fallback_reason": body.get("fallback_reason"),
        "error": error,
        "elapsed_ms": round(elapsed_ms, 3),
        "rec_model_version": body.get("rec_model_version"),
        "retriever_version": body.get("retriever_version"),
        "ranker_version": body.get("ranker_version"),
        "ranking_mode": body.get("ranking_mode"),
        "recommendations": body.get("recommendations"),
        "items": body.get("items"),
        "feature_revision": record_map.get("feature_revision", body.get("feature_revision")),
        "feature_read_at": record_map.get("feature_read_at", body.get("feature_read_at")),
        "feature_as_of_at": body.get("feature_as_of_at"),
        "session_as_of": session_meta.get("as_of"),
        "session_available_at": session_meta.get("available_at"),
        "recent_interest_as_of": recent_interest.get("as_of"),
        "user_batch_as_of": user_batch.get("as_of"),
        "candidate_batches": record_map.get("candidate_batches"),
        "popularity_as_of_at": record_map.get("popularity_as_of_at"),
        "today_interest_revisions": today_interest.get("revisions"),
        "feature_record": feature_record if isinstance(feature_record, dict) else None,
    }


class JsonlRecordSink:
    """Append replay recommendation records to a local JSONL file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("w", encoding="utf-8", newline="\n")
        self.written = 0

    def write(self, record: dict[str, Any]) -> None:
        self._handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
        self.written += 1

    def close(self) -> None:
        if not self._handle.closed:
            self._handle.flush()
            os.fsync(self._handle.fileno())
            self._handle.close()


class KafkaRecordSink:
    """Publish replay recommendation records to a dedicated Kafka topic (never rec_feedback)."""

    def __init__(self, bootstrap_servers: str, topic: str, *, producer: Any = None, enqueue_timeout_s: float = 3.0):
        if not topic or not topic.strip():
            raise ValueError("Output Kafka topic must not be empty")
        if topic.strip() == FORBIDDEN_FEEDBACK_TOPIC:
            raise ValueError("Replay recommendation records must not be written to rec_feedback")
        if not 0 < enqueue_timeout_s < float("inf"):
            raise ValueError("Kafka enqueue timeout must be finite and positive")
        self.enqueue_timeout_s = enqueue_timeout_s
        self.topic = topic.strip()
        if producer is None:
            from confluent_kafka import Producer

            self.producer = Producer({
                "bootstrap.servers": bootstrap_servers,
                "acks": "all",
                "enable.idempotence": True,
                "allow.auto.create.topics": False,
            })
        else:
            self.producer = producer
        self._errors: list[Any] = []
        self.written = 0

    def _on_delivery(self, err: Any, _msg: Any) -> None:
        if err is not None:
            self._errors.append(err)

    def write(self, record: dict[str, Any]) -> None:
        key = str(record["user_id"]).encode("utf-8")
        value = json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        deadline = monotonic() + self.enqueue_timeout_s
        while True:
            try:
                self.producer.produce(self.topic, key=key, value=value, on_delivery=self._on_delivery)
                break
            except BufferError:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("Kafka output queue remained full") from None
                self.producer.poll(min(0.05, remaining))
        self.producer.poll(0)
        self.written += 1

    def close(self) -> None:
        remaining = self.producer.flush(30)
        if remaining:
            raise TimeoutError(f"Kafka output flush timed out with {remaining} messages remaining")
        if self._errors:
            raise RuntimeError(f"Kafka delivery failed: {self._errors[0]}")


class CompositeRecordSink:
    """Fan out replay recommendation records to multiple sinks."""

    def __init__(self, *sinks: Any):
        self.sinks = list(sinks)

    def write(self, record: dict[str, Any]) -> None:
        for sink in self.sinks:
            sink.write(record)

    def close(self) -> None:
        first_error = None
        for sink in self.sinks:
            try:
                sink.close()
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error


class ReplayRequestGenerator:
    """Coordinate 10% user-hash sampling, Redis readiness checks, API calls, and clean draining."""

    def __init__(
        self,
        *,
        run_id: str,
        api_client: RecommendationApiClient,
        sink: Any,
        redis_client: Any = None,
        permille: int = DEFAULT_PERMILLE,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        redis_wait_timeout_s: float = DEFAULT_REDIS_WAIT_TIMEOUT_S,
        redis_poll_interval_s: float = DEFAULT_REDIS_POLL_INTERVAL_S,
        on_after_api: Callable[[CleanViewEvent], Any] | None = None,
    ):
        if not run_id or not run_id.strip():
            raise ValueError("replay_run_id is required")
        if type(permille) is not int or not 0 <= permille <= 1000:
            raise ValueError("permille must be an integer between 0 and 1000")
        if type(max_concurrency) is not int or max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        self.run_id = run_id.strip()
        self.api_client = api_client
        self.sink = sink
        self.redis_client = redis_client
        self.permille = permille
        self.max_concurrency = max_concurrency
        self.redis_wait_timeout_s = redis_wait_timeout_s
        self.redis_poll_interval_s = redis_poll_interval_s
        self._on_after_api = on_after_api

        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._write_lock = asyncio.Lock()
        self.inflight: set[asyncio.Task[Any]] = set()
        self._seen_event_ids: set[str] = set()
        self._closed = False
        self._task_error: BaseException | None = None

        self.input_events_seen = 0
        self.passed_replay_events = 0
        self.passed_replay_views = 0
        self.sampled_view_events = 0
        self.duplicate_sampled_views = 0
        self.api_calls_attempted = 0
        self.api_calls_http_200 = 0
        self.personalized_count = 0
        self.fallback_count = 0
        self.failed_count = 0
        self.records_written = 0
        self.drained_inflight_at_close = 0
        self.pending_at_exit = 0
        self.fallback_reasons: Counter[str] = Counter()
        self.redis_wait_counts: Counter[str] = Counter()
        self.failure_samples: list[dict[str, Any]] = []
        self._min_occurred: datetime | None = None
        self._max_occurred: datetime | None = None

    def _track_window(self, occurred_at: str) -> None:
        dt = _parse_utc(occurred_at)
        if self._min_occurred is None or dt < self._min_occurred:
            self._min_occurred = dt
        if self._max_occurred is None or dt > self._max_occurred:
            self._max_occurred = dt

    async def submit(self, raw_event: dict[str, Any]) -> bool:
        """Inspect one event and schedule a replay recommendation request if it is a sampled view."""
        if self._closed:
            raise RuntimeError("Cannot submit events after generator close")
        self.input_events_seen += 1
        if (
            isinstance(raw_event, dict)
            and raw_event.get("source") not in INTERACTIVE_SOURCES
            and (raw_event.get("replay_run_id") or raw_event.get("run_id")) == self.run_id
            and (raw_event.get("judge_result") == "passed" or (
                raw_event.get("judge_result") is None and raw_event.get("status") == "accepted"
            ))
        ):
            self.passed_replay_events += 1

        event = parse_clean_event(raw_event, expected_run_id=self.run_id)
        if event is None:
            return False

        self.passed_replay_views += 1
        self._track_window(event.occurred_at)
        if not replay_sample_user(event.user_id, self.permille):
            return False
        if event.event_id in self._seen_event_ids:
            self.duplicate_sampled_views += 1
            return False

        self._seen_event_ids.add(event.event_id)
        self.sampled_view_events += 1
        await self._semaphore.acquire()
        if self._closed:
            self._semaphore.release()
            raise RuntimeError("Cannot submit events after generator close")
        task = asyncio.create_task(self._run_one(event))
        self.inflight.add(task)
        task.add_done_callback(self._task_done)
        return True

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        self.inflight.discard(task)
        if not task.cancelled():
            error = task.exception()
            if error is not None and self._task_error is None:
                self._task_error = error

    async def _finish_sink_operation(self, operation, *args):
        # Native writes cannot be stopped by cancelling the awaiting coroutine.
        # Retain the task and defer cancellation until it releases the sink.
        worker = asyncio.create_task(asyncio.to_thread(operation, *args))
        cancelled = None
        while True:
            try:
                await asyncio.shield(worker)
                return cancelled
            except asyncio.CancelledError as exc:
                if worker.cancelled():
                    raise
                cancelled = exc

    async def _run_one(self, event: CleanViewEvent) -> None:
        try:
            started = monotonic()
            request_id = str(uuid4())
            wait_status = await wait_for_redis_application(
                self.redis_client,
                event,
                timeout_s=self.redis_wait_timeout_s,
                poll_interval_s=self.redis_poll_interval_s,
            )
            self.redis_wait_counts[wait_status] += 1
            replay_at = await resolve_replay_at(self.redis_client, event)
            payload = {
                "source": "replay",
                "user_id": event.user_id,
                "page": "detail",
                "current_product_id": event.product_id,
                "pending": False,
                "last_action_position": {
                    "run_id": event.replay_run_id,
                    "partition": event.behavior_partition,
                    "offset": event.behavior_offset,
                },
                "replay_status": "replaying",
                "replay_run_id": event.replay_run_id,
                "replay_at": replay_at,
            }
            self.api_calls_attempted += 1
            http_status, body, error = await self.api_client.recommend(request_id, payload)
            elapsed_ms = (monotonic() - started) * 1000
            if self._on_after_api is not None:
                hook_result = self._on_after_api(event)
                if asyncio.iscoroutine(hook_result):
                    await hook_result

            record = build_recommendation_record(
                event,
                request_id=request_id,
                replay_at=replay_at,
                redis_wait_status=wait_status,
                http_status=http_status,
                response_body=body,
                error=error,
                elapsed_ms=elapsed_ms,
            )
            async with self._write_lock:
                cancelled = await self._finish_sink_operation(self.sink.write, record)
                self.records_written += 1

            if record["status"] == "error":
                self.failed_count += 1
                if len(self.failure_samples) < 20:
                    self.failure_samples.append({
                        "event_id": event.event_id,
                        "user_id": event.user_id,
                        "request_id": record["request_id"],
                        "http_status": http_status,
                        "error": error,
                    })
            else:
                self.api_calls_http_200 += 1
                if record["status"] == "fallback":
                    self.fallback_count += 1
                    self.fallback_reasons[str(record.get("fallback_reason") or "unknown")] += 1
                else:
                    self.personalized_count += 1
            if cancelled is not None:
                raise cancelled
        finally:
            self._semaphore.release()

    async def drain(self, timeout_s: float = DEFAULT_DRAIN_TIMEOUT_S) -> int:
        """Settle every peer before surfacing a task failure or timeout."""
        pending = list(self.inflight)
        self.drained_inflight_at_close += len(pending)
        if pending:
            try:
                await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=timeout_s)
            except BaseException:
                for task in pending:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                raise
        # A failed task may already have left inflight before shutdown began.
        if self._task_error is not None:
            raise self._task_error
        return len(pending)

    async def close(self, *, drain_timeout_s: float = DEFAULT_DRAIN_TIMEOUT_S) -> dict[str, Any]:
        """Stop submissions, settle requests and native writes, then close sinks."""
        self._closed = True
        error = None
        try:
            await self.drain(timeout_s=drain_timeout_s)
        except BaseException as exc:
            error = exc
        self.pending_at_exit = sum(not task.done() for task in self.inflight)
        try:
            cancelled = await self._finish_sink_operation(self.sink.close)
            if cancelled is not None:
                raise cancelled
        except BaseException as exc:
            if error is None:
                raise
            logger.warning("replay sink close also failed: %s", type(exc).__name__)
        if error is not None:
            raise error
        return self.summary()

    def summary(self) -> dict[str, Any]:
        span_seconds = None
        if self._min_occurred is not None and self._max_occurred is not None:
            span_seconds = round((self._max_occurred - self._min_occurred).total_seconds(), 3)
        counts_match = (
            self.sampled_view_events == self.api_calls_attempted == self.records_written
            and self.pending_at_exit == 0
        )
        return {
            "replay_run_id": self.run_id,
            "permille": self.permille,
            "input_events_seen": self.input_events_seen,
            "passed_replay_events": self.passed_replay_events,
            "passed_replay_views": self.passed_replay_views,
            "sampled_view_events": self.sampled_view_events,
            "duplicate_sampled_views": self.duplicate_sampled_views,
            "api_calls_attempted": self.api_calls_attempted,
            "api_calls_http_200": self.api_calls_http_200,
            "personalized_count": self.personalized_count,
            "fallback_count": self.fallback_count,
            "failed_count": self.failed_count,
            "records_written": self.records_written,
            "drained_inflight_at_close": self.drained_inflight_at_close,
            "pending_at_exit": self.pending_at_exit,
            "counts_match": counts_match,
            "zero_failures": self.failed_count == 0,
            "fallback_reasons": dict(self.fallback_reasons),
            "redis_wait_counts": dict(self.redis_wait_counts),
            "failure_samples": list(self.failure_samples),
            "window_start_occurred_at": (
                self._min_occurred.isoformat(timespec="milliseconds").replace("+00:00", "Z")
                if self._min_occurred else None
            ),
            "window_end_occurred_at": (
                self._max_occurred.isoformat(timespec="milliseconds").replace("+00:00", "Z")
                if self._max_occurred else None
            ),
            "replay_span_seconds": span_seconds,
        }


def reconcile_records_file(path: Path, summary: dict[str, Any]) -> dict[str, Any]:
    """Verify written JSONL records against generator counters and required feature provenance."""
    records_path = Path(path)
    total_lines = 0
    unique_events: set[str] = set()
    duplicate_events = 0
    personalized_records = 0
    personalized_missing_provenance = 0
    fallback_records = 0
    error_records = 0

    with records_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped:
                continue
            total_lines += 1
            row = json.loads(stripped)
            event_id = row.get("event_id")
            if event_id in unique_events:
                duplicate_events += 1
            elif isinstance(event_id, str):
                unique_events.add(event_id)

            status = row.get("status")
            if status == "ok":
                personalized_records += 1
                has_revision = isinstance(row.get("feature_revision"), str) and bool(row["feature_revision"])
                has_batches = (
                    row.get("recent_interest_as_of") is not None
                    or row.get("user_batch_as_of") is not None
                    or bool(row.get("candidate_batches"))
                    or row.get("popularity_as_of_at") is not None
                )
                has_today_revisions = isinstance(row.get("today_interest_revisions"), dict)
                if not (has_revision and has_batches and has_today_revisions):
                    personalized_missing_provenance += 1
            elif status == "fallback":
                fallback_records += 1
            else:
                error_records += 1

    sampled = summary["sampled_view_events"]
    attempted = summary["api_calls_attempted"]
    written = summary["records_written"]
    reconciled = (
        sampled == attempted == written == total_lines == len(unique_events)
        and duplicate_events == 0
        and summary.get("pending_at_exit", 0) == 0
        and personalized_missing_provenance == 0
    )
    return {
        "reconciled": reconciled,
        "sampled_view_events": sampled,
        "api_calls_attempted": attempted,
        "records_written": written,
        "jsonl_line_count": total_lines,
        "unique_event_ids": len(unique_events),
        "duplicate_event_ids": duplicate_events,
        "personalized_records": personalized_records,
        "personalized_missing_provenance": personalized_missing_provenance,
        "fallback_records": fallback_records,
        "error_records": error_records,
    }


@asynccontextmanager
async def _optional_replay_redis():
    if not os.environ.get("REC_FEATURE_REDIS_URL") and not os.environ.get("REC_FEATURE_SENTINELS"):
        yield None
        return
    async with feature_clients() as clients:
        yield clients.get(0)


async def _run_from_jsonl(generator: ReplayRequestGenerator, input_path: Path, stop_event: asyncio.Event) -> None:
    with Path(input_path).open("r", encoding="utf-8") as handle:
        for line in handle:
            if stop_event.is_set():
                break
            stripped = line.strip()
            if not stripped:
                continue
            await generator.submit(json.loads(stripped))


async def _run_from_kafka(
    generator: ReplayRequestGenerator,
    *,
    bootstrap_servers: str,
    topic: str,
    group_id: str,
    stop_event: asyncio.Event,
    stop_at_end: bool,
) -> None:
    from confluent_kafka import Consumer, KafkaError, OFFSET_BEGINNING, TopicPartition

    consumer = Consumer({
        "bootstrap.servers": bootstrap_servers,
        "group.id": group_id,
        "enable.auto.commit": False,
        "auto.offset.reset": "earliest",
        "enable.partition.eof": stop_at_end,
        "partition.assignment.strategy": "range",
        "group.protocol": "classic",
    })
    snapshot_end: dict[int, int] = {}
    next_offsets: dict[int, int] = {}
    assigned = False

    def snapshot_complete() -> bool:
        return bool(snapshot_end) and all(
            next_offsets[number] >= end for number, end in snapshot_end.items()
        )

    def on_assign(_consumer: Any, partitions: list[Any]) -> None:
        nonlocal assigned
        if not stop_at_end:
            for part in partitions:
                if part.offset < 0:
                    part.offset = OFFSET_BEGINNING
            return
        numbers = {part.partition for part in partitions}
        if not numbers or (snapshot_end and numbers != set(snapshot_end)):
            raise RuntimeError("Replay snapshot partition assignment changed; restart the complete snapshot")
        for part in partitions:
            watermarks = _consumer.get_watermark_offsets(part, timeout=5)
            if watermarks is None:
                raise RuntimeError("Cannot establish the retained replay snapshot")
            low, high = watermarks
            if part.partition not in snapshot_end:
                snapshot_end[part.partition] = high
                next_offsets[part.partition] = low
            elif not low <= next_offsets[part.partition] <= high:
                raise RuntimeError("Unfinished replay snapshot is outside Kafka retention")
            part.offset = next_offsets[part.partition]
        # Reassignment resumes the consumed prefix without extending the snapshot.
        _consumer.assign(partitions)
        finished = [part for part in partitions if part.offset >= snapshot_end[part.partition]]
        if finished:
            _consumer.pause(finished)
        assigned = True

    def on_revoke(_consumer: Any, _partitions: list[Any]) -> None:
        nonlocal assigned
        assigned = False

    consumer.subscribe([topic], on_assign=on_assign, on_revoke=on_revoke, on_lost=on_revoke)
    try:
        while not stop_event.is_set():
            msg = await asyncio.to_thread(consumer.poll, 0.2)
            if msg is not None:
                error = msg.error()
                if error and error.code() != KafkaError._PARTITION_EOF:
                    raise RuntimeError(f"Kafka consume error: {error}")
                if stop_at_end:
                    number = msg.partition()
                    if not assigned or number not in snapshot_end:
                        raise RuntimeError("Received a replay record without snapshot ownership")
                    # EOF is a next position; ordinary messages carry their own offset.
                    position = msg.offset() if error else msg.offset() + 1
                    if not error and next_offsets[number] <= msg.offset() < snapshot_end[number]:
                        await generator.submit(json.loads(msg.value().decode("utf-8")))
                    was_finished = next_offsets[number] >= snapshot_end[number]
                    next_offsets[number] = max(next_offsets[number], position)
                    if not was_finished and next_offsets[number] >= snapshot_end[number]:
                        consumer.pause([TopicPartition(topic, number)])
                elif not error:
                    # Only the envelope's behavior/origin position identifies Redis work.
                    await generator.submit(json.loads(msg.value().decode("utf-8")))
            if stop_at_end and assigned and snapshot_complete():
                break
        if stop_at_end and not snapshot_complete():
            raise RuntimeError("Replay snapshot stopped before all starting end offsets were consumed")
    finally:
        consumer.close()


async def run_cli(args: argparse.Namespace) -> int:
    token = Path(args.token_file).read_text(encoding="ascii").strip()
    api_client = RecommendationApiClient(args.api_url, token, timeout_s=args.api_timeout_s)
    sinks: list[Any] = [JsonlRecordSink(args.output_jsonl)]
    if args.output_topic:
        if not args.kafka_bootstrap:
            raise ValueError("--kafka-bootstrap is required with --output-topic")
        sinks.append(KafkaRecordSink(args.kafka_bootstrap, args.output_topic))
    sink = CompositeRecordSink(*sinks) if len(sinks) > 1 else sinks[0]

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            signal.signal(sig, lambda *_args: loop.call_soon_threadsafe(stop_event.set))

    async with _optional_replay_redis() as redis_client:
        generator = ReplayRequestGenerator(
            run_id=args.run_id,
            api_client=api_client,
            sink=sink,
            redis_client=redis_client,
            permille=args.permille,
            max_concurrency=args.max_concurrency,
            redis_wait_timeout_s=args.redis_wait_timeout_s,
            redis_poll_interval_s=args.redis_poll_interval_s,
        )
        try:
            if args.input_jsonl:
                await _run_from_jsonl(generator, args.input_jsonl, stop_event)
            else:
                if not args.kafka_bootstrap:
                    raise ValueError("--kafka-bootstrap is required when reading from --input-topic")
                await _run_from_kafka(
                    generator,
                    bootstrap_servers=args.kafka_bootstrap,
                    topic=args.input_topic,
                    group_id=args.group_id,
                    stop_event=stop_event,
                    stop_at_end=args.stop_at_end,
                )
        finally:
            summary = await generator.close(drain_timeout_s=args.drain_timeout_s)

    reconciliation = reconcile_records_file(args.output_jsonl, summary)
    report = {"summary": summary, "reconciliation": reconciliation}
    if args.summary_output:
        summary_path = Path(args.summary_output)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if reconciliation["reconciled"] and summary["zero_failures"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--permille", type=int, default=DEFAULT_PERMILLE)
    parser.add_argument("--api-url", default="http://127.0.0.1:8000/internal/recommendations")
    parser.add_argument("--token-file", type=Path, default=Path("/run/secrets/recommendation_token"))
    outputs = parser.add_mutually_exclusive_group(required=True)
    outputs.add_argument("--output-jsonl", type=Path)
    outputs.add_argument("--retraining-root", type=Path, help="Shared PVC retraining directory")
    parser.add_argument("--summary-output", type=Path)
    parser.add_argument("--output-topic")
    parser.add_argument("--kafka-bootstrap")
    parser.add_argument("--input-jsonl", type=Path)
    parser.add_argument("--input-topic", default="rec_behavior_clean")
    parser.add_argument("--group-id", default="rec_replay_request_generator")
    parser.add_argument("--stop-at-end", action="store_true")
    parser.add_argument("--max-concurrency", type=int, default=DEFAULT_MAX_CONCURRENCY)
    parser.add_argument("--api-timeout-s", type=float, default=DEFAULT_API_TIMEOUT_S)
    parser.add_argument("--redis-wait-timeout-s", type=float, default=DEFAULT_REDIS_WAIT_TIMEOUT_S)
    parser.add_argument("--redis-poll-interval-s", type=float, default=DEFAULT_REDIS_POLL_INTERVAL_S)
    parser.add_argument("--drain-timeout-s", type=float, default=DEFAULT_DRAIN_TIMEOUT_S)
    return parser


def generator_args(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.retraining_root is None:
        return args
    root = args.retraining_root
    if (args.summary_output is not None or not re.fullmatch("[a-z0-9-]{1,63}", args.run_id)
            or not root.is_absolute() or not root.is_dir()):
        parser.error("Require an existing shared root, safe run ID and managed summary path")
    directory = root / "requests" / args.run_id
    if directory.resolve() != directory:
        parser.error("Redirected replay output")
    # Creating the run directory exclusively prevents a restart truncating captured data.
    directory.mkdir(parents=True, exist_ok=False)
    args.output_jsonl = directory / "responses.jsonl"
    args.summary_output = directory / "summary.json"
    return args


def main() -> int:
    args = generator_args()
    return asyncio.run(run_cli(args))


if __name__ == "__main__":
    raise SystemExit(main())
