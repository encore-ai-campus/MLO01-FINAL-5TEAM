import json
import re
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings

from . import payments
from django.db import DatabaseError, InterfaceError
from django.http import Http404, HttpResponseBadRequest, HttpResponse
from django.shortcuts import render, redirect
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET
from redis.exceptions import RedisError

from .accounts import realtime_allowed
from .catalog_history import (
    CatalogClockUnavailable, cards_for_product_ids, catalog_categories, catalog_page, catalog_time, history_order_columns,
)
from . import coupon_wallet
from .recommendations import recommendation_screen_token
from .product_display import (
    active_department, category_departments, category_display, category_icon, category_title, product_display_names,
)
from .views import CART_PRODUCT_LIMIT, cart_db_unavailable, cart_snapshot, establish_guest, guest_id, summarize_lines
from .screen_events import SESSION_COOKIE, page_session_id


FREE_SHIPPING_THRESHOLD = 100_000
BASE_SHIPPING_FEE = 3_000


def shipping_summary(total, *, price_units=(), historical_catalog=False):
    price_units = tuple(price_units)
    dollar_prices = (
        all(unit in ("", "USD", "$") for unit in price_units)
        if price_units else historical_catalog
    )
    apply_krw_shipping = not historical_catalog and all(unit == "원" for unit in price_units)
    if not apply_krw_shipping:
        return {
            "summary_prefix": "$" if dollar_prices else "", "summary_unit": "", "apply_krw_shipping": False,
            "remaining": 0, "progress_pct": 0, "is_free": False,
            "shipping_fee": 0, "final_total": total,
        }
    remaining = max(0, FREE_SHIPPING_THRESHOLD - total)
    fee = 0 if total == 0 or remaining == 0 else BASE_SHIPPING_FEE
    return {
        "summary_prefix": "", "summary_unit": "원", "apply_krw_shipping": True,
        "remaining": remaining, "progress_pct": min(100, round(total * 100 / FREE_SHIPPING_THRESHOLD)),
        "is_free": remaining == 0, "shipping_fee": fee, "final_total": total + fee,
    }


def product_schema(card):
    data = {"@context": "https://schema.org", "@type": "Product", "sku": card["id"],
            "name": card["label"], "category": card["category_display"]}
    if card["brand"]:
        data["brand"] = {"@type": "Brand", "name": card["brand"]}
    if card["price"] is not None and not card["historical"]:
        data["offers"] = {"@type": "Offer", "priceCurrency": "KRW", "price": card["price"],
                          "url": f"/store/products/{card['id']}/"}
    return data


def safe_json_ld(data):
    encoded = json.dumps(data, ensure_ascii=False).translate({
        ord("<"): "\\u003c", ord(">"): "\\u003e", ord("&"): "\\u0026",
    })
    return mark_safe(encoded)


def base_context(request, screen, product=None, *, departments=()):
    guest = establish_guest(request)
    explicit_at = request.GET.get("at", "")
    # catalog_time already read this request's clock, including a cached failure.
    # Error pages reuse that result and must not query the database again for their menu.
    clock = getattr(request, "_store_replay_clock", None)
    user = getattr(request, "user", None)
    return {
        "screen": screen, "raw_session_id": f"web-{request.web_session_id}", "guest": guest,
        "catalog_at": explicit_at, "time_query": "?" + urlencode({"at": explicit_at}) if explicit_at else "",
        "cart_product_limit": CART_PRODUCT_LIMIT, "past_catalog": bool(explicit_at),
        "initial_cart": summarize_lines([]), "cart_quantity": 0, "cart_total": 0,
        "all_products": [], "cart_lines": [], "historical_catalog": True,
        "category_departments": list(departments),
        "selected_department": request.GET.get("department", ""),
        "category_title": category_title(request.GET.get("category"), request.GET.get("department")),
        "active_department": active_department(request.GET.get("category"), request.GET.get("department")),
        "default_category_icon": category_icon(),
        "shipping": shipping_summary(0, historical_catalog=True),
        "recommendation_context": recommendation_screen_token(request, guest, screen, product),
        "reflection_poll_interval_ms": settings.REFLECTION_POLL_INTERVAL_MS,
        "reflection_timeout_ms": settings.REFLECTION_TIMEOUT_MS,
        "replay_status": clock.status if clock is not None else "clock_unavailable",
        "replay_run_id": clock.run_id if clock is not None else None,
        "scope_observed_at": getattr(clock, "scope_observed_at", None),
        "auth_state": "auth" if user is not None and user.is_authenticated else "anon",
        # Separate browser queues across logins without exposing the cookie or account ID.
        "login_scope": getattr(user, "login_scope", ""),
        "analysis_disabled": not realtime_allowed(request),
        "chat_enabled": settings.CHAT_ENABLED and screen == "home" and not request.GET.get("at"),
        "login_unavailable": getattr(user, "is_unavailable", False),
        "toss_enabled": payments.enabled(),
        "purchase_timeout_ms": settings.PURCHASE_TIMEOUT_MS,
    }


def product_label(label, product_id):
    """Hide generated identifiers in display text, keeping model numbers and sizes."""
    text = (label or "").strip()
    if text in {str(product_id), f"상품 {product_id}", f"상품 #{product_id}"}:
        return "상품"
    return re.sub(r"(?:^|\s+)#\d{4,}$", "", text) or "상품"


def screen_product(card):
    return {**card, "label": product_label(card.get("label"), card["id"])}


def browser_cards(cards):
    # Django serializes Decimal as a JSON string. Convert only the browser copy;
    # catalog/purchase cards retain the database price type for their own calculations.
    return [{**card, "price": float(card["price"]) if card["price"] is not None else None}
            for card in cards]


def store_context(request, screen, at, visible_products=(), *, departments=None):
    product = visible_products[0] if screen == "detail" and visible_products else None
    if departments is None:
        departments = category_departments(key for key, _ in catalog_categories(at))
    context = base_context(request, screen, product, departments=departments)
    card_map = {card["id"]: card for card in visible_products}
    try:
        snapshot = cart_snapshot(context["guest"], at=at, resolved_cards=card_map)
        historical_catalog = bool(history_order_columns()) or any(
            card.get("historical", False) for card in visible_products
        )
    except (DatabaseError, InterfaceError) as error:
        if not cart_db_unavailable(error):
            raise
        context.update(cart_unavailable=True, all_products=browser_cards(card_map.values()))
        return context
    lines = []
    for row in snapshot["items"]:
        pid = row["product_id"]
        card = card_map.get(pid)
        if card is None:
            card = {"id": pid, "label": "상품", "brand_display": "브랜드 미제공",
                    "category_display": "기타", "category_icon": category_icon(), "price": None, "price_unit": ""}
            card_map[pid] = card
        subtotal = card["price"] * row["quantity"] if card["price"] is not None else None
        lines.append({"product": screen_product(card), "quantity": row["quantity"], "subtotal": subtotal})
    total = round(float(sum(line["subtotal"] or 0 for line in lines)), 6)
    snapshot["total"] = total
    context.update(
        initial_cart=snapshot, cart_quantity=snapshot["quantity"], cart_total=total,
        all_products=browser_cards(card_map.values()), cart_lines=lines, historical_catalog=historical_catalog,
        shipping=shipping_summary(
            total, price_units=(line["product"].get("price_unit", "") for line in lines),
            historical_catalog=historical_catalog,
        ),
        missing_prices=any(line["subtotal"] is None for line in lines),
    )
    return context


def screen_view(screen):
    def decorate(view):
        @require_GET
        @never_cache
        @ensure_csrf_cookie
        @wraps(view)
        def serve(request, *args, **kwargs):
            request.web_session_id = page_session_id(request)
            try:
                response = view(request, catalog_time(request), *args, **kwargs)
            except ValueError as exc:
                return HttpResponseBadRequest(str(exc), content_type="text/plain; charset=utf-8")
            except (DatabaseError, InterfaceError, CatalogClockUnavailable) as error:
                if isinstance(error, (DatabaseError, InterfaceError)) and not cart_db_unavailable(error):
                    raise
                message = "상품 정보를 잠시 불러올 수 없습니다. 잠시 후 다시 시도해 주세요."
                if request.headers.get("X-Catalog-Fragment") == "1":
                    return HttpResponse(message, status=503)
                product_id = kwargs.get("product_id")
                context = base_context(request, screen, {"id": product_id} if product_id else None)
                context.update(catalog_unavailable=True, cart_unavailable=True, unavailable_message=message,
                               product_id=kwargs.get("product_id", ""), products=[])
                response = render(request, f"store_{screen}.html", context)
            response.set_cookie(SESSION_COOKIE, request.web_session_id, max_age=30 * 24 * 60 * 60,
                                path="/", samesite="Lax", secure=request.is_secure())
            return response
        return serve
    return decorate


@screen_view("home")
def home(request, at):
    context = store_context(request, "home", at)
    context["category_options"] = [(child["key"], child["label"])
                                   for group in context["category_departments"] for child in group["children"]]
    return render(request, "store_home.html", context)


@screen_view("catalog")
def catalog(request, at):
    result = catalog_page(at, request.GET)
    result["products"] = [screen_product(card) for card in result["products"]]
    for key, page in (("previous_url", result["page"] - 1), ("next_url", result["page"] + 1)):
        query = request.GET.copy()
        query["page"] = page
        result[key] = "?" + query.urlencode()
    result["catalog_at"] = request.GET.get("at", "")
    result["time_query"] = "?" + urlencode({"at": result["catalog_at"]}) if result["catalog_at"] else ""
    result["default_category_icon"] = category_icon()
    if request.headers.get("X-Catalog-Fragment") == "1":
        return render(request, "_store_catalog_results.html", result)
    context = store_context(request, "catalog", at, result["products"],
                            departments=result["category_departments"])
    context.update(result)
    context["json_ld"] = safe_json_ld({
        "@context": "https://schema.org", "@type": "ItemList",
        "itemListElement": [{"@type": "ListItem", "position": i, "item": product_schema(card)}
                            for i, card in enumerate(result["products"], start=1)],
    })
    return render(request, "store_catalog.html", context)


@screen_view("detail")
def detail(request, at, product_id):
    card = cards_for_product_ids(at, [product_id]).get(product_id)
    if card is None:
        raise Http404("해당 시점의 상품이 없습니다.")
    card = screen_product(card)
    context = store_context(request, "detail", at, [card])
    context.update(product=card, product_id=product_id,
                   current_qty=next((line["quantity"] for line in context["cart_lines"]
                                     if line["product"]["id"] == product_id), 0),
                   json_ld=safe_json_ld(product_schema(card)))
    return render(request, "store_detail.html", context)


@screen_view("cart")
def cart(request, at):
    context = store_context(request, "cart", at)
    clock = getattr(request, "_store_replay_clock", None)
    if clock and "at" not in request.GET and not context.get("cart_unavailable"):
        owner = coupon_wallet.owner_key(request, context["raw_session_id"])
        grant = coupon_wallet.active(owner, clock.run_id, clock.at)
        if grant:
            context["wallet_coupon"] = grant
            reduction = coupon_wallet.discount(context["cart_total"], grant.percent)
            context["shipping"]["final_total"] = round(context["shipping"]["final_total"] - float(reduction), 6)
    return render(request, "store_cart.html", context)


@require_GET
@never_cache
@ensure_csrf_cookie
def complete(request, checkout_id):
    from .purchase import load_receipt

    guest = guest_id(request)
    if guest is None or SESSION_COOKIE not in request.COOKIES:
        return redirect("store-home")
    request.web_session_id = page_session_id(request)
    try:
        receipt = load_receipt(guest, f"web-{request.web_session_id}", str(checkout_id))
    except (RedisError, DatabaseError, InterfaceError):
        return HttpResponse("구매 결과를 잠시 확인할 수 없습니다.", status=503,
                            content_type="text/plain; charset=utf-8")
    if not receipt:
        return redirect("store-home")
    # Refresh presentation names only; the paid quantity and price remain the receipt snapshot.
    try:
        names = product_display_names(item["product_id"] for item in receipt["items"])
    except (DatabaseError, InterfaceError):
        names = {}
    for item in receipt["items"]:
        item["label"] = product_label(
            names.get(item["product_id"]) or item.get("label") or item.get("brand_display") or item.get("brand"),
            item["product_id"],
        )
        item["category_display"] = category_display(item.get("category_code") or item.get("category"),
                                                    item.get("category_id"))
        item["category_icon"] = category_icon(item.get("category_code") or item.get("category"))
    try:
        at = catalog_time(request)
        departments = category_departments(key for key, _ in catalog_categories(at))
    except (DatabaseError, InterfaceError, CatalogClockUnavailable, ValueError):
        # Receipt amounts stay available even when current catalog navigation is unavailable.
        departments = []
    context = base_context(request, "complete", departments=departments)
    context["receipt"] = receipt
    if receipt["items"]:
        ids = [int(item["product_id"]) for item in receipt["items"]]
        context["recommendation_context"] = recommendation_screen_token(
            request, guest, "detail", {"id": str(ids[0]), "receipt_ids": ids},
        )
    return render(request, "store_complete.html", context)
