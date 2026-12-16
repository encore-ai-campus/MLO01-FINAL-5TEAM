import json
from functools import wraps
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.core.validators import validate_slug
from django.db import DatabaseError, InterfaceError, OperationalError, transaction
from django.http import HttpRequest, JsonResponse
from django.middleware.csrf import get_token
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .catalog_history import (
    CatalogClockUnavailable, cards_for_product_ids, catalog_time, history_order_columns, sample_card,
)
from .db_retry import is_transient, run_db_retry
from .models import CART_QUANTITY_LIMIT, Cart, CartAction, CartLine, Product
from .product_display import category_icon


GUEST_COOKIE = "local_cart_guest"
GUEST_SALT = "store.guest-cart"
CART_PRODUCT_LIMIT = 200


def guest_id(request):
    value = request.session.get("guest_id") or request.get_signed_cookie(
        GUEST_COOKIE, default=None, salt=GUEST_SALT,
    )
    if value is None:
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def establish_guest(request):
    current_guest = guest_id(request) or uuid4()
    if "guest_id" not in request.session:
        request.session["guest_id"] = str(current_guest)
    return current_guest


def cart_snapshot(cart_id, *, at=None, request=None, resolved_cards=None):
    return run_db_retry(lambda: _cart_snapshot(
        cart_id, at=at, request=request, resolved_cards=resolved_cards,
    ))


@transaction.atomic
def _cart_snapshot(cart_id, *, at=None, request=None, resolved_cards=None):
    if cart_id is None:
        return summarize_lines([], revision=0)
    revision = Cart.objects.select_for_update().filter(pk=cart_id).values_list("revision", flat=True).first()
    if revision is None:
        return summarize_lines([], revision=0)
    quantities = dict(CartLine.objects.filter(cart_id=cart_id).order_by("pk").values_list(
        "product_id", "quantity",
    ))
    if not quantities:
        return summarize_lines([], revision=revision)
    sample_by_id = {
        product.catalog_id: (product.pk, sample_card(product))
        for product in Product.objects.filter(catalog_id__in=quantities).order_by("art")
    }
    # Public sample IDs are real catalog IDs: resolve them at the same time
    # as purchase.prepare instead of preferring their fixed display prices.
    historical_ids = [str(pid) for pid in quantities if pid > 0]
    cards = {}
    if historical_ids:
        if at is None and history_order_columns():
            at = catalog_time(request if request is not None else HttpRequest())
        cards = {key: card for key, card in cards_for_product_ids(at, historical_ids).items()
                 if card["historical"]}
    priced_rows = []
    line_details = {}
    for catalog_id, count in quantities.items():
        if catalog_id < 0 and catalog_id in sample_by_id:
            product_key, card = sample_by_id[catalog_id]
        else:
            product_key = str(catalog_id)
            card = cards.get(product_key)
        if resolved_cards is not None and card is not None:
            resolved_cards[product_key] = card
        price = card["price"] if card else None
        priced_rows.append((product_key, count, price))
        # Return the values used for this total, including missing prices, so
        # the browser never combines a new total with its initial catalog card.
        line_details[product_key] = {
            "price": float(price) if price is not None else None,
            "subtotal": round(float(count * price), 6) if price is not None else None,
            "price_unit": card.get("price_unit", "") if card else "",
            "label": card.get("label", f"상품 #{product_key}") if card else f"상품 #{product_key}",
            "category_icon": card.get("category_icon") or category_icon(card.get("category_code") or card.get("category"))
            if card else category_icon(),
        }
    return {**summarize_lines(priced_rows, revision=revision), "line_details": line_details}


def summarize_lines(rows, revision=0):
    items = []
    quantity = 0
    total = 0
    for product_id, count, price in rows:
        items.append({"product_id": product_id, "quantity": count})
        quantity += count
        total += count * (price or 0)
    return {"items": items, "quantity": quantity, "total": round(float(total), 6), "revision": revision}


def cart_db_unavailable(error):
    # Read-only transactions and missing table privileges are separate
    # PostgreSQL errors even when the database connection itself is healthy.
    return (isinstance(error, (OperationalError, InterfaceError)) or is_transient(error)
            or getattr(error.__cause__, "sqlstate", None) == "42501")


def empty_cart_on_outage():
    return {**summarize_lines([]), "unavailable": True}


def api_error(message, status):
    return JsonResponse({"error": message}, status=status)


def csrf_failure(request, reason=""):
    return JsonResponse({"error": "요청을 확인할 수 없습니다. 화면을 새로고침한 뒤 다시 시도해 주세요.",
                         "code": "csrf_rejected"}, status=403)


@require_GET
@never_cache
def csrf_token(request):
    from .screen_events import SESSION_COOKIE, valid_uuid4

    cookie = request.COOKIES.get(SESSION_COOKIE)
    if not valid_uuid4(cookie) or request.headers.get("X-Web-Session") != f"web-{cookie}":
        return api_error("화면 세션을 확인해 주세요.", 403)
    # Renew only the CSRF cookie. Never establish a guest or an analysis session here.
    get_token(request)
    return JsonResponse({"raw_session_id": f"web-{cookie}"})


def cart_response(view):
    @wraps(view)
    def respond(request):
        try:
            return view(request)
        except CatalogClockUnavailable:
            return api_error("장바구니를 잠시 불러올 수 없습니다.", 503)
        except (DatabaseError, InterfaceError) as error:
            if not cart_db_unavailable(error):
                raise
            return api_error("장바구니를 잠시 불러올 수 없습니다.", 503)
        except ValueError as exc:
            return api_error(str(exc), 400)
    return respond


@require_GET
@never_cache
@ensure_csrf_cookie
@cart_response
def cart_detail(request):
    return JsonResponse(cart_snapshot(establish_guest(request), request=request))


def parse_json_request(request, required, optional=(), missing_msg="필수 요청 값을 확인해 주세요."):
    current_guest = guest_id(request)
    if current_guest is None:
        return None, api_error("상점 화면을 다시 열어 장바구니를 시작해 주세요.", 403)
    if request.content_type != "application/json":
        return None, api_error("JSON 형식으로 요청해 주세요.", 415)
    try:
        payload = json.loads(request.body)
    except (ValueError, RecursionError):
        return None, api_error("요청 본문의 JSON 형식을 확인해 주세요.", 400)
    allowed = required | set(optional)
    if not isinstance(payload, dict) or not required.issubset(payload.keys()) or not payload.keys() <= allowed:
        return None, api_error(missing_msg, 400)
    event_value = payload["event_id"]
    if not isinstance(event_value, str):
        return None, api_error("이벤트 ID 형식을 확인해 주세요.", 400)
    try:
        event_id = UUID(event_value)
    except ValueError:
        return None, api_error("이벤트 ID 형식을 확인해 주세요.", 400)
    return (current_guest, payload, event_id), None


def resolve_catalog_id(key):
    """Keep sample URL slugs at the HTTP boundary; store bigint catalog IDs."""
    if not isinstance(key, str) or len(key) > 50:
        raise ValueError("상품 ID 형식을 확인해 주세요.")
    try:
        validate_slug(key)
    except ValidationError as exc:
        raise ValueError("상품 ID 형식을 확인해 주세요.") from exc
    if key.isascii() and key.isdecimal() and not key.startswith("0") and int(key) < 2**63:
        return int(key)
    return Product.objects.filter(pk=key).values_list("catalog_id", flat=True).first()


def mutate_cart(request, kind):
    return run_db_retry(lambda: _mutate_cart(request, kind))


def _mutate_cart(request, kind):
    required = {"event_id"}
    if kind != "clear":
        required.add("product_id")
    if kind == "update":
        required.add("quantity")
    optional = ("expected_revision",) if kind in {"update", "remove", "clear"} else ()
    parsed, error = parse_json_request(request, required, optional=optional)
    if error is not None:
        return error
    guest, payload, event_id = parsed
    expected_revision = payload.get("expected_revision")
    if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 0):
        return api_error("장바구니 버전 형식을 확인해 주세요.", 400)
    target = payload.get("quantity") if kind == "update" else (0 if kind in {"remove", "clear"} else None)
    if kind == "update" and (type(target) is not int or not 0 <= target <= CART_QUANTITY_LIMIT):
        return api_error(f"수량은 0 이상 {CART_QUANTITY_LIMIT} 이하의 정수로 입력해 주세요.", 400)
    key = payload.get("product_id")
    catalog_id = None if kind == "clear" else resolve_catalog_id(key)
    if kind != "clear" and catalog_id is None:
        return api_error("상품을 찾을 수 없습니다.", 404)
    at = None
    with transaction.atomic():
        # One cart lock serializes first writes and retries from different tabs.
        cart, _ = Cart.objects.select_for_update().get_or_create(pk=guest)
        existing = CartAction.objects.filter(cart=cart, event_id=event_id).first()
        if existing is not None:
            if (existing.action_type, existing.product_id, existing.target_quantity) != (kind, catalog_id, target):
                return api_error("이미 다른 요청에 사용한 이벤트 ID입니다.", 409)
        elif expected_revision is not None and cart.revision != expected_revision:
            return JsonResponse(
                {
                    "error": "다른 탭에서 장바구니가 변경되었습니다. 최신 수량을 확인해 주세요.",
                    "cart": cart_snapshot(cart.pk, request=request),
                },
                status=409,
            )
        elif kind == "clear":
            lines = CartLine.objects.filter(cart=cart)
            delta = -sum(lines.values_list("quantity", flat=True))
            lines.delete()
        else:
            line = CartLine.objects.filter(cart=cart, product_id=catalog_id).first()
            before = line.quantity if line else 0
            after = before + 1 if kind == "add" else target
            if after > CART_QUANTITY_LIMIT:
                transaction.set_rollback(True)
                return api_error(f"상품당 최대 {CART_QUANTITY_LIMIT}개까지만 담을 수 있습니다.", 400)
            if line is None and after and CartLine.objects.filter(cart=cart).count() >= CART_PRODUCT_LIMIT:
                transaction.set_rollback(True)
                return api_error(f"장바구니에는 최대 {CART_PRODUCT_LIMIT}종류의 상품을 담을 수 있습니다.", 400)
            if line is None or after > before:
                if catalog_id < 0:
                    found = True
                else:
                    sample_exists = line is None and Product.objects.filter(catalog_id=catalog_id).exists()
                    if sample_exists and not history_order_columns():
                        found = True
                    else:
                        at = catalog_time(request)
                        card = cards_for_product_ids(at, [key]).get(key)
                        found = bool(card and card["historical"])
                if not found:
                    transaction.set_rollback(True)
                    return api_error("상품을 찾을 수 없습니다.", 404)
            delta = after - before
            if line is None and after:
                CartLine.objects.create(cart=cart, product_id=catalog_id, quantity=after)
            elif line is not None and not after:
                line.delete()
            elif line is not None:
                line.quantity = after
                line.save(update_fields=["quantity"])
        if existing is None:
            CartAction.objects.create(
                cart=cart, event_id=event_id, action_type=kind, product_id=catalog_id,
                quantity_delta=delta, target_quantity=target,
                delivery_status="pending", eligible_at=timezone.now(),
            )
            cart.revision += 1
            cart.save(update_fields=["revision", "updated_at"])
        state = cart_snapshot(cart.pk, at=at, request=request)
    return JsonResponse({"cart": state, "replayed": existing is not None, "event_id": str(event_id)})


@require_POST
@cart_response
def cart_add(request):
    return mutate_cart(request, "add")


@require_POST
@cart_response
def cart_update(request):
    return mutate_cart(request, "update")


@require_POST
@cart_response
def cart_remove(request):
    return mutate_cart(request, "remove")


@require_POST
@cart_response
def cart_clear(request):
    return mutate_cart(request, "clear")
