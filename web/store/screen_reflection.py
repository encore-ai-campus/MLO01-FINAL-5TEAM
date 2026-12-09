"""다음 화면이 열린 뒤의 반영 확인과 한 번짜리 쿠폰 안내."""
import json
from http.client import HTTPException
from uuid import uuid4

from django.conf import settings
from django.core import signing
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from redis.exceptions import RedisError

from .projection import redis_client
from .recommendations import UpstreamRejected, internal_request, screen_inputs, session_scope
from .replay_clock import ReplayClockUnavailable, read_clock
from .purchase import purchase_marker
from .screen_events import valid_uuid4
from .views import api_error


def _page(request, *, include_detail=False):
    fields = screen_inputs(request)
    pages = {"home", "list", "cart", "detail"} if include_detail else {"home", "list", "cart"}
    if fields.get("page") not in pages:
        raise signing.BadSignature("No reflection check on this screen")
    return fields


def _clock_and_query(request, fields):
    clock = read_clock(request)
    if clock.status not in {"replaying", "operator_paused", "no_replay"}:
        raise ReplayClockUnavailable("This screen cannot confirm the current session")
    return {
        "raw_session_id": fields["raw_session_id"], "pending": fields["pending"],
        "last_action_position": fields["last_action_position"], "replay_status": clock.status,
        "replay_run_id": clock.run_id, "replay_at": clock.at.isoformat(),
    }


def _coupon_salt(request, fields):
    # Bind the approval to the exact rendered page, signed-in user and screen-entry checkpoint.
    checkpoint = json.dumps(fields["last_action_position"], sort_keys=True, separators=(",", ":"))
    return "store.screen.coupon." + json.dumps([request.headers["X-Recommendation-Context"],
                                                  fields.get("user_id"), checkpoint])


def _marker_clear(query):
    # The API must pass this purchase checkpoint before trusting a session's purchased=0.
    # Its current session ID, not this marker's wall-clock TTL, decides coupon eligibility.
    try:
        raw = redis_client().get(purchase_marker(query["raw_session_id"], query["replay_run_id"]))
        if raw is None:
            return True
        position = json.loads(raw)
        if (not isinstance(position, dict) or position.keys() != {"run_id", "partition", "offset"}
                or position["run_id"] != query["replay_run_id"]
                or type(position["partition"]) is not int or not 0 <= position["partition"] < 2**31
                or type(position["offset"]) is not int or not 0 <= position["offset"] < 2**63):
            return False
        query["last_purchase_position"] = position
        return True
    except (RedisError, UnicodeError, ValueError, TypeError):
        return False


def _inactive_checkpoint(request, query, row):
    """Stop waiting only when neither a serving session nor a recent receipt remains.

    This grants no personalization or coupon proof. A later page checks the server
    again, so an action reflected after the receipt retention window can recover.
    """
    if query["pending"] or row.get("status") != "pending" or row.get("reason") != "session_missing":
        return False
    position = query["last_action_position"]
    event_id = request.headers.get("X-Action-Event-ID", "")
    if (not position or position["run_id"] != query["replay_run_id"]
            or not event_id.startswith("web:") or not valid_uuid4(event_id[4:])):
        return False
    # A fresh accepted action (including purchase items) retains this key for
    # RETRY_SECONDS. Even a pinned wire without its ACK still requires waiting.
    key = f"web:view:{query['raw_session_id']}:{event_id}"
    if redis_client().exists(key):
        return False
    # A purchase may have completed while the API was checking its session.
    if not _marker_clear(query):
        return False
    purchase = query.get("last_purchase_position")
    return not purchase or (purchase["run_id"] == position["run_id"]
                            and purchase["partition"] == position["partition"]
                            and purchase["offset"] <= position["offset"])


@require_GET
@never_cache
def reflection(request):
    try:
        fields = _page(request, include_detail=True)
    except signing.BadSignature:
        return api_error("화면 세션을 확인해 주세요.", 403)
    except (ValueError, RecursionError):
        return api_error("행동 수신 확인 값을 확인해 주세요.", 400)

    result = {"status": "unavailable", "session_scope": None, "coupon_token": None}
    try:
        query = _clock_and_query(request, fields)
        if fields.get("page") != "detail" and not _marker_clear(query):
            return JsonResponse(result)
        row = internal_request("/internal/screen/reflection", str(uuid4()), query, timeout=2)
        if fields.get("page") != "detail" and _inactive_checkpoint(request, query, row):
            return JsonResponse({**result, "status": "no_session"})
        if row.get("status") not in {"pending", "applied", "no_session", "unavailable"}:
            return JsonResponse(result)
        result["status"] = row["status"]
        sid, writer = row.get("session_id"), row.get("writer_run_id")
        if sid and writer:
            scope = session_scope({**fields, **query}, writer, sid)
            result["session_scope"] = scope
            if fields.get("page") != "detail" and row["status"] == "applied" and row.get("can_check_coupon") is True:
                result["coupon_token"] = signing.dumps(
                    [query["replay_run_id"], writer, sid], salt=_coupon_salt(request, fields)
                )
    except (ReplayClockUnavailable, OSError, HTTPException, UpstreamRejected, ValueError, RedisError):
        pass
    return JsonResponse(result)


@require_POST
@never_cache
def coupon(request):
    try:
        fields = _page(request)
        proof = request.headers.get("X-Coupon-Context") or ""
        if len(proof) > 4096:
            raise signing.BadSignature("Invalid coupon confirmation")
        run, writer, sid = signing.loads(
            proof, salt=_coupon_salt(request, fields),
            max_age=max(1, settings.REFLECTION_TIMEOUT_MS / 1000),
        )
    except signing.BadSignature:
        return api_error("쿠폰 조회를 위한 화면 반영 확인이 필요합니다.", 403)
    except (ValueError, RecursionError):
        return api_error("행동 수신 확인 값을 확인해 주세요.", 400)

    prediction = None
    try:
        query = _clock_and_query(request, fields)
        if not query["pending"] and query["replay_run_id"] == run and _marker_clear(query):
            query.update(expected_session_id=sid, expected_writer_run_id=writer)
            row = internal_request("/internal/screen/coupon", str(uuid4()), query,
                                   timeout=settings.REC_REQUEST_TIMEOUT_S + 1)
            prediction = row.get("prediction_id")
    except (ReplayClockUnavailable, OSError, HTTPException, UpstreamRejected, ValueError, RedisError):
        pass
    return JsonResponse({"prediction_id": prediction})
