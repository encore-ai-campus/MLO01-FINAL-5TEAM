import json
import logging
from math import isfinite
import os
from select import select
from threading import local
from datetime import timedelta
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from django.conf import settings
from django.core import signing
from django.db import DatabaseError, InterfaceError
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import exploration
from .accounts import realtime_allowed, analysis_user_id
from .replay_clock import ReplayClockUnavailable, read_clock
from .catalog_history import cards_for_product_ids, make_card
from .failure_log import Failure
from .models import CartAction
from .product_display import apply_display_names, matches_catalog_category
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
    if request.GET.get("at"):
        fields["catalog_at"] = request.GET["at"]
    category = None
    if screen == "catalog":
        category = request.GET.get("category") or request.GET.get("department")
    if product:
        category = product.get("category")
        product_id = product["id"]
        if len(product_id) <= 19 and product_id.isascii() and product_id.isdecimal() and 0 < int(product_id) < 2**63:
            fields["current_product_id"] = int(product_id)
    if product and "receipt_ids" in product:
        fields["excluded_ids"] = product["receipt_ids"]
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
    if user_id := analysis_user_id(request):
        fields["user_id"] = user_id
    if not realtime_allowed(request):
        fields["popular_only"] = True
    return fields


def session_scope(context, writer, session):
    parts = [context["raw_session_id"], context.get("user_id"), context.get("replay_run_id"), writer, session]
    return salted_hmac("store.screen.history", json.dumps(parts), algorithm="sha256").hexdigest()


class UpstreamRejected(Exception):
    def __init__(self, status):
        self.status = status


# One idle upstream socket per WSGI thread. Never share in-flight responses.
_upstream = local()
_KEEPALIVE_PATHS = frozenset({
    "/internal/recommendations", "/internal/recommendations/detail", "/internal/screen/reflection",
})


def _take_idle(host):
    cached = getattr(_upstream, "idle", None)
    if cached is None:
        return None
    _upstream.idle = None
    owner, address, since, client = cached
    if (owner == os.getpid() and address == host and perf_counter() - since < 2
            and client.sock is not None):
        try:
            if not select([client.sock], [], [], 0)[0]:
                client.sock.settimeout(2)
                return client
        except (OSError, ValueError):
            pass
    client.close()
    return None


def internal_request(path, request_id, context, *, timeout):
    if path != "/internal/screen/coupon":
        return _call_api(path, request_id, context, timeout=timeout)
    started = perf_counter()
    try:
        return _call_api(path, request_id, context, timeout=timeout)
    except (UpstreamRejected, OSError, HTTPException, ValueError) as exc:
        # The coupon proxy deliberately returns 200 with no prediction on failure.
        Failure("coupon", 200, request_id, started).log(logger, "coupon_api", exc,
                upstream=exc.status if isinstance(exc, UpstreamRejected) else "-")
        raise


def _api_headers(path, context, request_id):
    token = Path("/run/secrets/recommendation_token").read_text(encoding="ascii").strip()
    if not token:
        raise ValueError("The recommendation service token is empty")
    headers = {"Authorization": f"Bearer {token}", "X-Request-ID": request_id}
    if path == "/internal/recommendations" and exploration.request_draw(context):
        headers["X-Home-Exploration"] = "1"
    return headers


def _call_api(path, request_id, context, *, timeout):
    headers = _api_headers(path, context, request_id)
    host = settings.RECOMMENDATION_API_HOST
    reusable = path in _KEEPALIVE_PATHS
    client = _take_idle(host) if reusable else None
    reused = client is not None
    if client is None:
        client = HTTPConnection(host, timeout=2)
    started = perf_counter()
    try:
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
        if reusable and getattr(response, "will_close", True) is False and client.sock is not None:
            _upstream.idle = (os.getpid(), host, perf_counter(), client)
            client = None
        return payload
    finally:
        # No automatic replay of an ambiguous POST, especially a coupon claim.
        if client is not None:
            client.close()
        logger.debug("upstream request_id=%s elapsed_ms=%.2f reused=%s",
                     request_id, (perf_counter() - started) * 1000, reused)


def _display_cards(payload, at):
    """Decorate ranked output only: display names never become recommendation inputs."""
    started = perf_counter()
    rows = {str(row.get("product_id", row.get("item_id"))): row
            for row in payload.get("items", []) if isinstance(row, dict)}
    recommended = [str(pid) for pid in payload.get("recommendations", [])]
    recent = []
    for row in payload.get("recent_viewed_products", [])[:20]:
        pid = row.get("product_id", row.get("item_id", row.get("id"))) if isinstance(row, dict) else row
        if pid is not None and str(pid) not in recent:
            recent.append(str(pid))
    wanted = list(dict.fromkeys([*recommended, *recent]))
    cards = {}
    for pid in wanted:
        row = rows.get(pid, {})
        category = row.get("category_code") or row.get("category")
        cards[pid] = make_card(pid, category, row.get("category_code"), row.get("category_id"),
                               row.get("brand"), row.get("price"), row.get("price"), historical=True)
    try:
        resolved = cards_for_product_ids(at, wanted) if at is not None else {}
        missing = [card for pid, card in cards.items() if pid not in resolved]
        apply_display_names(missing)
        cards.update(resolved)
    except (DatabaseError, InterfaceError) as exc:
        Failure("recommendation", 200, payload.get("request_id", "-"), started).log(logger, "display_catalog", exc)

    def fields(pid):
        card = cards[pid]
        return {"label": card["label"], "category_display": card["category_display"],
                "category_icon": card["category_icon"],
                "category_code": card["category_code"], "category_id": card["category_id"],
                "price": float(card["price"]) if card["price"] is not None else None,
                "price_unit": card["price_unit"]}

    payload["items"] = [{**rows.get(pid, {}), "item_id": pid, **fields(pid)} for pid in recommended]
    payload["recent_viewed_products"] = [
        {**cards[pid], **fields(pid)} for pid in recent
    ]


def _prepare_detail(request, request_id, context, purchased):
    if "raw_session_id" in context and context.get("replay_status") in {
        "no_replay", "replaying", "operator_paused",
    }:
        # Purchase checkpoints are scoped to this browser and replay run.
        # A local import avoids the reflection proxy's dependency on this module.
        from .screen_reflection import _marker_clear

        context.setdefault("replay_run_id", None)
        if not _marker_clear(context, kind="recommendation", request_id=request_id):
            return False
    if context.get("replay_status") == "no_replay":
        # Accepted purchases can commit before DE has reflected them in Redis.
        # CartAction has no replay run: use this additional fence only for live traffic.
        history = CartAction.objects.filter(
            cart_id=guest_id(request), action_type="purchase", product_id__gt=0,
            created_at__gte=timezone.now() - timedelta(days=30),
        ).values_list("product_id", flat=True).distinct()
        context["excluded_ids"] = sorted(set(history).union(purchased))
    return True


def _exclude_receipt_items(payload, purchased):
    # Also guard against a stale or fallback ranking containing a purchased item.
    if not purchased:
        return
    blocked = {str(pid) for pid in purchased}
    payload["recommendations"] = [pid for pid in payload.get("recommendations", []) if str(pid) not in blocked]
    payload["items"] = [row for row in payload.get("items", [])
                        if str(row.get("product_id", row.get("item_id"))) not in blocked]


def _filter_catalog(payload, context):
    category = context.get("category_key") if context.get("page") == "list" else None
    if category or context.get("request_purpose") == "home_popular":
        # The generic fallback can fill a short category ranking with overall
        # bestsellers. Check the final catalog metadata before showing cards.
        payload["items"] = [
            row for row in payload.get("items", [])
            if type(row.get("price")) in (int, float) and isfinite(row["price"]) and row["price"] > 0
            and (not category or matches_catalog_category(
                row.get("category_code") or str(row.get("category_id") or "unknown"), category,
            ))
        ]
        visible = {str(row["item_id"]) for row in payload["items"]}
        payload["recommendations"] = [pid for pid in payload.get("recommendations", [])
                                      if str(pid) in visible]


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
        # A signed catalog page always displays category popularity, including older clients.
        if context.get("page") == "list" or (
            context and context.get("page") != "detail"
            and request.headers.get("X-Recommendation-Mode") == "popular"
        ):
            context["popular_only"] = True
        purpose = request.headers.get("X-Recommendation-Purpose")
        if purpose is not None:
            if purpose != "home_popular":
                raise ValueError("Invalid recommendation purpose")
            if context.get("page") != "home" or not context.get("popular_only"):
                raise signing.BadSignature("Home popularity requires a signed home screen and popular mode")
            context["request_purpose"] = purpose
    except signing.BadSignature:
        return JsonResponse({"request_id": request_id, "detail": "화면 세션을 확인해 주세요."}, status=403)
    except (ValueError, RecursionError):
        return JsonResponse({"request_id": request_id, "detail": "행동 수신 확인 값을 확인해 주세요."}, status=400)
    stage = "clock"
    try:
        display_at = None
        catalog_at = context.pop("catalog_at", None)
        if os.environ.get("REDIS_URL"):
            try:
                clock = read_clock(request)
                display_at = clock.at
                if catalog_at:
                    selected = parse_datetime(catalog_at)
                    if selected is None or not timezone.is_aware(selected) or selected > clock.at:
                        raise ValueError("Invalid signed catalog timestamp")
                    display_at = selected
                context["replay_status"] = clock.status
                if clock.run_id is not None:
                    context["replay_run_id"] = clock.run_id
                if clock.run_id is not None or "raw_session_id" in context:
                    context["replay_at"] = display_at.isoformat()
            except ReplayClockUnavailable as exc:
                Failure("recommendation", 200, request_id, started).log(logger, stage, exc, reason="clock")
                context["replay_status"] = "clock_unavailable"
                if exc.failure_reason == "redis_timeout":
                    context["clock_failure_reason"] = "redis_timeout"
        elif context:
            context["replay_status"] = "clock_unavailable"
        purchased = context.get("excluded_ids", ())
        detail = context.get("page") == "detail"
        stage = "purchase_history"
        if detail and not _prepare_detail(request, request_id, context, purchased):
            return JsonResponse(error, status=503)
        path = "/internal/recommendations/detail" if detail else "/internal/recommendations"
        stage = "recommendation_api"
        payload = internal_request(path, request_id, context,
                                   timeout=settings.REC_REQUEST_TIMEOUT_S + 1)
        stage = "display"
        _exclude_receipt_items(payload, purchased)
        exploration.prepare_card(payload, context)
        sid, writer = payload.pop("screen_session_id", None), payload.pop("screen_writer_run_id", None)
        if "raw_session_id" in context and sid and writer:
            payload["session_scope"] = session_scope(context, writer, sid)
        if "raw_session_id" in context:
            display_started = perf_counter()
            _display_cards(payload, display_at)
            logger.debug("display_cards request_id=%s elapsed_ms=%.2f", request_id,
                         (perf_counter() - display_started) * 1000)
        _filter_catalog(payload, context)
    except UpstreamRejected as exc:
        Failure("recommendation", 502, request_id, started).log(logger, stage, exc, upstream=exc.status)
        return JsonResponse(error, status=502)
    except (OSError, HTTPException, ValueError, DatabaseError, InterfaceError) as exc:
        Failure("recommendation", 503, request_id, started).log(logger, stage, exc)
        return JsonResponse(error, status=503)

    logger.info("recommendation request_id=%s upstream_status=200 elapsed_ms=%.2f",
                request_id, (perf_counter() - started) * 1000)
    return JsonResponse(payload)
