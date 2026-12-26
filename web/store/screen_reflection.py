"""다음 화면이 열린 뒤의 반영 확인과 한 번짜리 쿠폰 안내."""
import json
import logging
from time import perf_counter
from http.client import HTTPException
from uuid import uuid4

from django.conf import settings
from django.core import signing
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from redis.exceptions import RedisError

from . import coupon_wallet
from .accounts import realtime_allowed
from .failure_log import Failure
from .projection import redis_client
from .recommendations import UpstreamRejected, internal_request, screen_inputs, session_scope
from .replay_clock import ReplayClockUnavailable, read_clock
from .purchase import purchase_marker
from .views import api_error


def _page(request, *, include_detail=False):
    fields = screen_inputs(request)
    pages = {"home", "list", "cart", "detail"} if include_detail else {"home", "list", "cart"}
    if fields.get("page") not in pages:
        raise signing.BadSignature("No reflection check on this screen")
    return fields


logger = logging.getLogger(__name__)


def _clock_and_query(request, fields):
    started = perf_counter()
    try:
        return _query(request, fields)
    except (ReplayClockUnavailable, OSError, ValueError, RedisError) as exc:
        kind = "coupon" if request.method == "POST" else "reflection"
        Failure(kind, 200, uuid4(), started).log(logger, "clock", exc, reason="clock")
        raise


def _query(request, fields):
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


def _marker_clear(query, *, kind="coupon", request_id=None):
    started = perf_counter()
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
            raise ValueError("Invalid purchase marker")
        query["last_purchase_position"] = position
        return True
    except (RedisError, UnicodeError, ValueError, TypeError) as exc:
        Failure(kind, 503 if kind == "recommendation" else 200, request_id or uuid4(), started).log(logger, "purchase_marker", exc, reason="redis" if isinstance(exc, RedisError) else "invalid_marker")
        return False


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
    if not realtime_allowed(request):
        return JsonResponse(result)
    try:
        query = _clock_and_query(request, fields)
        if fields.get("page") != "detail" and not _marker_clear(query, kind="reflection"):
            return JsonResponse(result)
        row = internal_request("/internal/screen/reflection", str(uuid4()), query, timeout=2)
        # Only the API's processed position can establish application/expiry.
        # A client event ID or an expired 600-second receipt cannot prove that
        # this checkpoint was processed before its current-session record vanished.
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
    if not realtime_allowed(request):
        return api_error("쿠폰을 확인할 수 없습니다.", 403)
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

    try:
        query = _clock_and_query(request, fields)
        if not query["pending"] and query["replay_run_id"] == run and _marker_clear(query):
            query.update(expected_session_id=sid, expected_writer_run_id=writer)
            return _grant_response(request, query, fields, sid)
    except (ReplayClockUnavailable, OSError, HTTPException, UpstreamRejected, ValueError, RedisError):
        pass
    return JsonResponse({"prediction_id": None})


def _grant_response(request, query, fields, sid):
    def claim():
        row = internal_request("/internal/screen/coupon", str(uuid4()), query,
                               timeout=settings.REC_REQUEST_TIMEOUT_S + 1)
        return row.get("prediction_id")

    owner = coupon_wallet.owner_key(request, query["raw_session_id"])
    grant = coupon_wallet.issue(owner, query["replay_run_id"], sid, read_clock(request).at, claim)
    result = {"prediction_id": grant.prediction_id if grant else None}
    if grant and fields.get("page") == "cart":
        result.update(percent=grant.percent, expires_at=grant.expires_at.isoformat())
    return JsonResponse(result)
