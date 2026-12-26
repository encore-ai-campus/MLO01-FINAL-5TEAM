"""추천 카드 노출과 클릭 로그를 피드백 토픽(rec_feedback)으로 발행한다."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone
import json
import os
from threading import BoundedSemaphore
from time import monotonic, sleep
from uuid import uuid4

from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from kafka.errors import KafkaError
from redis.exceptions import RedisError

from . import exploration
from .projection import redis_client
from .accounts import account_unavailable, realtime_allowed, analysis_user_id
from .replay_clock import ReplayClockUnavailable, read_clock
from .screen_events import (
    DELIVERY_SECONDS,
    PIN_MESSAGE,
    PUBLISH_WORKERS,
    RESPONSE_SECONDS,
    SAVE_ACK,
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
_EXPLORATION_FIELDS = {"is_exploration", "exploration_token"}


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
    """Validate the screen payload before verifying its optional signed card."""
    if not isinstance(payload, dict) or not _COMMON_REQUIRED.issubset(payload.keys()):
        return False
    allowed = _IMPRESSION_ALLOWED if kind == "impression" else _CLICK_ALLOWED
    if _EXPLORATION_FIELDS.intersection(payload):
        token = payload.get("exploration_token")
        # Previously signed cards remain valid through a rollout or rollback.
        # admit_feedback verifies the signature, replay and browser binding.
        if (payload.get("is_exploration") is not True
                or payload["position"] != exploration.POSITION
                or not isinstance(token, str) or not 0 < len(token) <= 2048 or not token.isascii()
                or (kind == "impression" and payload.get("is_fallback") is not False)
                or (kind == "click" and payload["log_id"] == payload["impression_id"])):
            return False
        allowed = allowed | _EXPLORATION_FIELDS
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
    """Keep the v2 wire unchanged for all cards outside the home draw."""
    occurred_at = wire_time(clock.at)
    is_impression = kind == "impression"
    message = {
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
    if payload.get("is_exploration") is True:
        message.update(schema_version="3", is_exploration=True, rec_model_version=payload["rec_model_version"])
        # In v3 only a click references a parent. The impression's own ID is log_id.
        if is_impression:
            message["impression_id"] = None
    return message


def _wait_for_receipt(store, key, wire, deadline):
    """A concurrent request owns the send. Only reuse its committed receipt."""
    until = min(deadline - 0.05, monotonic() + 0.25)
    delay = 0.01
    while True:
        left = until - monotonic()
        if left <= 0:
            raise ScreenUnavailable
        sleep(min(delay, left))
        saved, receipt = store.hmget(key, "wire", "ack")
        if saved != wire:
            raise ScreenUnavailable
        if receipt:
            try:
                return JsonResponse(json.loads(receipt))
            except (ValueError, TypeError) as exc:
                raise ScreenUnavailable from exc
        delay = min(0.05, delay * 2)


def _publish_in_worker(kind, payload, user_id, clock, topic, store, deadline):
    # Reuse the behavior publisher's 10-minute receipt and ownership lease.
    # Keep transport timestamps in the first wire; a retry must not re-date it.
    key = f"rec:feedback:delivery:{payload['raw_session_id']}:{payload['log_id']}"
    identity = {
        "kind": kind, "payload": payload, "user_id": user_id,
        "replay_run_id": clock.run_id, "topic": topic,
    }
    wire, ack = store.hmget(key, "wire", "ack")
    if wire is None:
        wire = json.dumps(
            {"identity": identity, "message": feedback_message(user_id, payload, clock, kind)},
            ensure_ascii=False, allow_nan=False,
        )
    owner = uuid4().hex
    while True:
        try:
            pinned_message = json.loads(wire)
            if pinned_message["identity"] != identity:
                return api_error("다른 피드백에 사용한 로그 ID입니다.", 409)
            message = pinned_message["message"]
            if ack:
                return JsonResponse(json.loads(ack))
        except (ValueError, KeyError, TypeError) as exc:
            raise ScreenUnavailable from exc
        remaining_seconds(deadline)
        pinned, result = store.eval(PIN_MESSAGE, 1, key, wire, owner)
        if result == "busy":
            return _wait_for_receipt(store, key, wire, deadline)
        if pinned == wire and result is None:
            break
        # A competing worker may have pinned the same log before this request.
        wire, ack = pinned, result
    producer = behavior_producer()
    remaining_seconds(deadline)
    delivery = producer.send(
        topic, key=payload["raw_session_id"].encode(),
        value=json.dumps(message, ensure_ascii=False, allow_nan=False).encode(),
    )
    record = delivery.get(timeout=DELIVERY_SECONDS)
    receipt = {
        "log_id": payload["log_id"],
        "log_type": kind,
        "replay_run_id": clock.run_id,
        "topic": record.topic,
        "partition": record.partition,
        "offset": record.offset,
    }
    # The worker can record a late broker ACK after the HTTP response timed out.
    # Redis loss between broker commit and this write still needs downstream deduplication.
    acknowledged = store.eval(SAVE_ACK, 1, key, owner, json.dumps(receipt))
    if not acknowledged:
        raise ScreenUnavailable
    return JsonResponse(json.loads(acknowledged))


def admit_feedback(request, payload, kind):
    if not _slots.acquire(blocking=False):
        raise ScreenUnavailable
    job = None
    try:
        deadline = monotonic() + RESPONSE_SECONDS
        store = redis_client()
        clock = read_clock(request, client=store)
        if "exploration_token" in payload:
            model = exploration.verified_model_version(payload, kind, clock.run_id)
            if not model:
                return api_error("탐색 상품과 노출 정보를 확인해 주세요.", 400)
            payload = payload.copy()
            del payload["exploration_token"]
            payload["rec_model_version"] = model
        topic = clock.feedback_topic
        user_id = analysis_user_id(request)
        remaining_seconds(deadline)
        job = _workers.submit(_publish_in_worker, kind, payload, user_id, clock, topic, store, deadline)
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
    if not valid_uuid4(cookie):
        return api_error("화면 세션을 확인해 주세요.", 403)
    if payload["raw_session_id"] != f"web-{cookie}":
        return JsonResponse({"error": "화면 세션을 확인해 주세요.",
                             "code": "session_mismatch", "log_id": payload["log_id"]}, status=403)
    try:
        if account_unavailable(request):
            raise ScreenUnavailable
        if not realtime_allowed(request):
            return api_error("유효한 로그인 세션을 확인할 수 없습니다.", 409)
        return admit_feedback(request, payload, kind)
    except (ScreenUnavailable, ReplayClockUnavailable, FutureTimeout, RedisError, KafkaError):
        response = api_error("피드백 전송을 확인하지 못했습니다. 같은 로그 ID로 다시 시도해 주세요.", 503)
        response["Retry-After"] = "1"
        return response
