import json
import logging
import os
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from django.conf import settings
from django.core import signing
from django.http import JsonResponse
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .replay_clock import ReplayClockUnavailable, read_clock
from .screen_events import SESSION_COOKIE, valid_uuid4
from .views import guest_id


logger = logging.getLogger(__name__)

SCREEN_PAGES = {"home": "home", "catalog": "list", "detail": "detail", "cart": "cart"}


def _screen_salt(guest, browser):
    return f"store.recommendations.page.{guest}.{browser}"


def recommendation_screen_token(request, guest, screen, product=None):
    """Bind the rendered page to this cart session and analytics cookie."""
    if screen not in SCREEN_PAGES:
        return ""
    fields = {"page": SCREEN_PAGES[screen]}
    category = None
    if screen == "catalog":
        category = request.GET.get("category")
    if product:
        category = product.get("category")
        product_id = product["id"]
        if len(product_id) <= 19 and product_id.isascii() and product_id.isdecimal() and 0 < int(product_id) < 2**63:
            fields["current_product_id"] = int(product_id)
    if category and len(category) <= 255:
        fields["category_key"] = category
    return signing.dumps(fields, salt=_screen_salt(guest, request.web_session_id))


def screen_inputs(request):
    token = request.headers.get("X-Recommendation-Context")
    checkpoint = request.headers.get("X-Action-Checkpoint")
    if token is None and checkpoint is None:
        return {}
    browser = request.COOKIES.get(SESSION_COOKIE)
    guest = guest_id(request)
    if not token or guest is None or not valid_uuid4(browser):
        raise signing.BadSignature("Missing screen context")
    fields = signing.loads(token, salt=_screen_salt(guest, browser), max_age=30 * 24 * 60 * 60)
    if not checkpoint or len(checkpoint) > 1024:
        raise ValueError("Invalid action checkpoint")
    state = json.loads(checkpoint)
    if (not isinstance(state, dict) or state.keys() != {"pending", "last_action_position"}
            or type(state["pending"]) is not bool):
        raise ValueError("Invalid action checkpoint")
    position = state["last_action_position"]
    if position is not None:
        if not isinstance(position, dict) or position.keys() != {"run_id", "partition", "offset"}:
            raise ValueError("Invalid Kafka position")
        run, part, offset = position["run_id"], position["partition"], position["offset"]
        if (run is not None and (not isinstance(run, str) or not 0 < len(run) <= 255)
                or type(part) is not int or not 0 <= part < 2**31
                or type(offset) is not int or not 0 <= offset < 2**63):
            raise ValueError("Invalid Kafka position")
    fields.update(raw_session_id=f"web-{browser}", pending=state["pending"], last_action_position=position)
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        fields["user_id"] = f"web-{user.pk}"
    return fields


def session_scope(context, writer, session):
    parts = [context["raw_session_id"], context.get("user_id"), context.get("replay_run_id"), writer, session]
    return salted_hmac("store.screen.history", json.dumps(parts), algorithm="sha256").hexdigest()


class UpstreamRejected(Exception):
    def __init__(self, status):
        self.status = status


def internal_request(path, request_id, context, *, timeout):
    token = Path("/run/secrets/recommendation_token").read_text(encoding="ascii").strip()
    if not token:
        raise ValueError("The recommendation service token is empty")
    headers = {"Authorization": f"Bearer {token}", "X-Request-ID": request_id}
    with closing(HTTPConnection(settings.RECOMMENDATION_API_HOST, timeout=2)) as client:
        if context:
            headers["Content-Type"] = "application/json"
            client.request("POST", path, body=json.dumps(context), headers=headers)
        else:
            client.request("POST", path, headers=headers)
        client.sock.settimeout(timeout)
        response = client.getresponse()
        if response.status != 200:
            raise UpstreamRejected(response.status)
        payload = json.load(response)
    if not isinstance(payload, dict) or payload.get("request_id") != request_id:
        raise ValueError("Invalid internal API response")
    return payload


@require_GET
@never_cache
def recommendations(request):
    request_id = str(uuid4())
    started = perf_counter()
    error = {"request_id": request_id, "detail": "추천 API를 호출할 수 없습니다."}
    try:
        context = screen_inputs(request)
        if context.get("page") == "cart":
            raise signing.BadSignature("No recommendation shelf on this screen")
        if context and request.headers.get("X-Recommendation-Mode") == "popular":
            context["popular_only"] = True
    except signing.BadSignature:
        return JsonResponse({"request_id": request_id, "detail": "화면 세션을 확인해 주세요."}, status=403)
    except (ValueError, RecursionError):
        return JsonResponse({"request_id": request_id, "detail": "행동 수신 확인 값을 확인해 주세요."}, status=400)
    try:
        if os.environ.get("REDIS_URL"):
            try:
                clock = read_clock(request)
                context["replay_status"] = clock.status
                if clock.run_id is not None:
                    context["replay_run_id"] = clock.run_id
                if clock.run_id is not None or "raw_session_id" in context:
                    context["replay_at"] = clock.at.isoformat()
            except ReplayClockUnavailable as exc:
                context["replay_status"] = "clock_unavailable"
                if exc.failure_reason == "redis_timeout":
                    context["clock_failure_reason"] = "redis_timeout"
        elif context:
            context["replay_status"] = "clock_unavailable"
        payload = internal_request("/internal/recommendations", request_id, context,
                                   timeout=settings.REC_REQUEST_TIMEOUT_S + 1)
        sid, writer = payload.pop("screen_session_id", None), payload.pop("screen_writer_run_id", None)
        if "raw_session_id" in context and sid and writer:
            payload["session_scope"] = session_scope(context, writer, sid)
    except UpstreamRejected as exc:
        logger.warning("recommendation request_id=%s upstream_status=%d", request_id, exc.status)
        return JsonResponse(error, status=502)
    except (OSError, HTTPException, ValueError) as exc:
        logger.warning("recommendation request_id=%s error=%s", request_id, type(exc).__name__)
        return JsonResponse(error, status=503)

    logger.info("recommendation request_id=%s upstream_status=200 elapsed_ms=%.2f",
                request_id, (perf_counter() - started) * 1000)
    return JsonResponse(payload)
