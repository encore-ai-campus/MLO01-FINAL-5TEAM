"""추천 카드 노출과 클릭 로그를 피드백 토픽(rec_feedback)으로 발행한다."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone
import json
import os
from threading import BoundedSemaphore
from time import monotonic

from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from kafka.errors import KafkaError
from redis.exceptions import RedisError

from .projection import redis_client
from .replay_clock import ReplayClockUnavailable, read_clock
from .screen_events import (
    DELIVERY_SECONDS,
    PUBLISH_WORKERS,
    RESPONSE_SECONDS,
    SESSION_COOKIE,
    ScreenUnavailable,
    behavior_producer,
    remaining_seconds,
    valid_uuid4,
    wire_time,
)
from .views import api_error


FEEDBACK_WORKERS = max(1, int(os.environ.get("FEEDBACK_PUBLISH_WORKERS", str(PUBLISH_WORKERS))))
_slots = BoundedSemaphore(FEEDBACK_WORKERS)
_workers = ThreadPoolExecutor(max_workers=FEEDBACK_WORKERS, thread_name_prefix="screen-feedback")

_COMMON_REQUIRED = {"log_id", "impression_id", "request_id", "raw_session_id", "product_id", "position"}
_IMPRESSION_ALLOWED = _COMMON_REQUIRED | {
    "prediction_id",
    "rec_model_version",
    "is_fallback",
    "feature_revision",
    "feature_as_of_at",
    "feature_read_at",
    "interest_day_revisions",
    "interest7d_as_of_at",
}
_CLICK_ALLOWED = _COMMON_REQUIRED | {"prediction_id"}


def _optional_text(value, max_len):
    if value is None:
        return True
    return isinstance(value, str) and bool(value.strip()) and len(value) <= max_len


def _valid_interest_day_revisions(value):
    if value is None:
        return True
    if not isinstance(value, dict) or len(value) > 7:
        return False
    for day, item in value.items():
        if not isinstance(day, str) or not day.strip() or len(day) > 32:
            return False
        if not isinstance(item, dict) or item.keys() != {"run_id", "revision"}:
            return False
        if item["run_id"] is None or not _optional_text(item["run_id"], 255):
            return False
        if type(item["revision"]) is not int or not 0 <= item["revision"] < 2**63:
            return False
    return True


def _valid_product_id(value):
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 19
        and value.isascii()
        and value.isdecimal()
        and not value.startswith("0")
        and int(value) < 2**63
    )


def valid_feedback(payload, kind):
    """Validate impression or click feedback payload against the v2 topic contract."""
    if not isinstance(payload, dict) or not _COMMON_REQUIRED.issubset(payload.keys()):
        return False
    allowed = _IMPRESSION_ALLOWED if kind == "impression" else _CLICK_ALLOWED
    if not payload.keys() <= allowed:
        return False
    raw_session_id = payload["raw_session_id"]
    if not (
        valid_uuid4(payload["log_id"])
        and valid_uuid4(payload["impression_id"])
        and _optional_text(payload["request_id"], 128)
        and payload["request_id"] is not None
        and isinstance(raw_session_id, str)
        and raw_session_id.startswith("web-")
        and valid_uuid4(raw_session_id[4:])
        and _valid_product_id(payload["product_id"])
        and type(payload["position"]) is int
        and 1 <= payload["position"] <= 10
        and _optional_text(payload.get("prediction_id"), 128)
    ):
        return False
    if kind == "impression":
        return (
            payload["impression_id"] == payload["log_id"]
            and _optional_text(payload.get("rec_model_version"), 128)
            and type(payload.get("is_fallback")) is bool
            and _optional_text(payload.get("feature_revision"), 255)
            and _optional_text(payload.get("feature_as_of_at"), 64)
            and _optional_text(payload.get("feature_read_at"), 64)
            and _valid_interest_day_revisions(payload.get("interest_day_revisions"))
            and _optional_text(payload.get("interest7d_as_of_at"), 64)
        )
    return True


def feedback_message(user_id, payload, clock, kind):
    """Build a schema v2 impression or click event for rec_feedback."""
    occurred_at = wire_time(clock.at)
    is_impression = kind == "impression"
    return {
        "schema_version": "2",
        "log_id": payload["log_id"],
        "log_type": kind,
        "request_id": payload["request_id"],
        "source": "web",
        "replay_run_id": clock.run_id,
        "occurred_at": occurred_at,
        "replay_clock_at": occurred_at,
        "produced_at": wire_time(datetime.now(timezone.utc)),
        "user_id": user_id,
        "raw_session_id": payload["raw_session_id"],
        "impression_id": payload["impression_id"],
        "prediction_id": payload.get("prediction_id") if is_impression else None,
        "product_id": payload["product_id"],
        "position": payload["position"],
        "rec_model_version": payload.get("rec_model_version") if is_impression else None,
        "is_fallback": payload["is_fallback"] if is_impression else None,
        "feature_revision": payload.get("feature_revision") if is_impression else None,
        "feature_as_of_at": payload.get("feature_as_of_at") if is_impression else None,
        "feature_read_at": payload.get("feature_read_at") if is_impression else None,
        "interest_day_revisions": payload.get("interest_day_revisions") if is_impression else None,
        "interest7d_as_of_at": payload.get("interest7d_as_of_at") if is_impression else None,
    }


def _publish_in_worker(kind, payload, user_id, clock, topic, deadline):
    wire = json.dumps(
        feedback_message(user_id, payload, clock, kind),
        ensure_ascii=False,
        allow_nan=False,
    )
    producer = behavior_producer()
    remaining_seconds(deadline)
    delivery = producer.send(topic, key=payload["raw_session_id"].encode(), value=wire.encode())
    record = delivery.get(timeout=DELIVERY_SECONDS)
    return JsonResponse({
        "log_id": payload["log_id"],
        "log_type": kind,
        "replay_run_id": clock.run_id,
        "topic": record.topic,
        "partition": record.partition,
        "offset": record.offset,
    })


def admit_feedback(request, payload, kind):
    if not _slots.acquire(blocking=False):
        raise ScreenUnavailable
    job = None
    try:
        deadline = monotonic() + RESPONSE_SECONDS
        store = redis_client()
        clock = read_clock(request, client=store)
        topic = clock.feedback_topic
        user = getattr(request, "user", None)
        user_id = f"web-{user.pk}" if user is not None and user.is_authenticated else None
        remaining_seconds(deadline)
        job = _workers.submit(_publish_in_worker, kind, payload, user_id, clock, topic, deadline)
        job.add_done_callback(lambda _: _slots.release())
        return job.result(timeout=remaining_seconds(deadline))
    finally:
        if job is None:
            _slots.release()


@require_POST
@never_cache
def record_feedback(request, kind="impression"):
    if kind not in {"impression", "click"}:
        return api_error("지원하지 않는 피드백 유형입니다.", 404)
    if request.content_type != "application/json":
        return api_error("JSON 형식으로 보내 주세요.", 415)
    try:
        payload = json.loads(request.body)
    except (ValueError, RecursionError):
        return api_error("피드백 요청을 읽을 수 없습니다.", 400)
    if not valid_feedback(payload, kind):
        return api_error("로그 ID, 추천 요청 ID, 상품과 위치를 확인해 주세요.", 400)
    cookie = request.COOKIES.get(SESSION_COOKIE)
    if not valid_uuid4(cookie) or payload["raw_session_id"] != f"web-{cookie}":
        return api_error("화면 세션을 확인해 주세요.", 403)
    try:
        return admit_feedback(request, payload, kind)
    except (ScreenUnavailable, ReplayClockUnavailable, FutureTimeout, RedisError, KafkaError):
        response = api_error("피드백 전송을 확인하지 못했습니다. 같은 로그 ID로 다시 시도해 주세요.", 503)
        response["Retry-After"] = "1"
        return response
