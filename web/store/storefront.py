import json

from django.db import DatabaseError
from django.http import Http404
from django.shortcuts import render
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET

from .models import Product
from .views import cart_db_unavailable, cart_snapshot, empty_cart_on_outage, establish_guest


FREE_SHIPPING_THRESHOLD = 100_000
BASE_SHIPPING_FEE = 3_000

# 첫 DB 조회가 실패해도 초기 상품 4개를 표시한다.
SAMPLE_PRODUCTS = (
    ("air-earbuds", "오디오", 89_000, "샘플 오디오"),
    ("portable-speaker", "오디오", 59_000, "샘플 오디오"),
    ("mechanical-keyboard", "키보드", 119_000, "샘플 데스크"),
    ("wireless-mouse", "마우스", 39_000, "샘플 데스크"),
)
SAMPLE_BRANDS = {product_id: brand for product_id, _, _, brand in SAMPLE_PRODUCTS}


def product_card(product_id, category, price, brand):
    category = category or "카테고리 미제공"
    brand = brand or SAMPLE_BRANDS.get(product_id, "브랜드 미제공")
    return {
        "id": product_id,
        "label": f"{brand} · {category}",
        "category": category,
        "brand": brand,
        "price": price,
    }


# 개인 장바구니와 분리해, 조회가 끝난 공개 상품 목록만 통째로 교체한다.
_last_catalog = tuple(product_card(*product) for product in SAMPLE_PRODUCTS)


def serialize_json_ld(data):
    """JSON-LD의 HTML 스크립트 경계를 이스케이프한 뒤 템플릿에 넘긴다."""
    encoded = json.dumps(data, ensure_ascii=False).translate({
        ord("<"): "\\u003c", ord(">"): "\\u003e", ord("&"): "\\u0026",
    })
    return mark_safe(encoded)


def shipping_summary(total):
    remaining = max(0, FREE_SHIPPING_THRESHOLD - total)
    progress_pct = min(100, round((total / FREE_SHIPPING_THRESHOLD) * 100)) if FREE_SHIPPING_THRESHOLD else 100
    is_free = total >= FREE_SHIPPING_THRESHOLD
    shipping_fee = 0 if (total == 0 or is_free) else BASE_SHIPPING_FEE
    return {
        "threshold": FREE_SHIPPING_THRESHOLD,
        "base_fee": BASE_SHIPPING_FEE,
        "remaining": remaining,
        "progress_pct": progress_pct,
        "is_free": is_free,
        "shipping_fee": shipping_fee,
        "final_total": total + shipping_fee,
    }


def build_product_schema(card):
    return {
        "@context": "https://schema.org",
        "@type": "Product",
        "sku": card["id"],
        "name": card["label"],
        "category": card["category"],
        "brand": {"@type": "Brand", "name": card["brand"]},
        "offers": {
            "@type": "Offer",
            "priceCurrency": "KRW",
            "price": card["price"],
            "availability": "https://schema.org/InStock",
            "url": f"/store/products/{card['id']}/",
        },
    }


def build_catalog_json_ld(products):
    schema = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": "데스크룸 전체 상품",
        "numberOfItems": len(products),
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": idx,
                "item": build_product_schema(card),
            }
            for idx, card in enumerate(products, start=1)
        ],
    }
    return serialize_json_ld(schema)


def store_context(request):
    global _last_catalog
    current_guest = establish_guest(request)
    all_products = _last_catalog
    catalog_unavailable = True
    try:
        all_products = tuple(
            product_card(p.pk, p.category, p.price, getattr(p, "brand", None))
            for p in Product.objects.order_by("art")
        )
        _last_catalog = all_products
        catalog_unavailable = False
        snapshot = cart_snapshot(current_guest)
    except DatabaseError as error:
        if not cart_db_unavailable(error):
            raise
        snapshot = empty_cart_on_outage()

    product_map = {item["id"]: item for item in all_products}
    cart_lines = []
    for row in snapshot["items"]:
        card = product_map.get(row["product_id"])
        price = card["price"] if card else None
        cart_lines.append({
            "product_id": row["product_id"],
            "product": card,
            "quantity": row["quantity"],
            "subtotal": price * row["quantity"] if price is not None else None,
        })
    shipping = shipping_summary(snapshot["total"])
    return {
        "all_products": all_products,
        "product_map": product_map,
        "catalog_unavailable": catalog_unavailable,
        "cart_lines": cart_lines,
        "cart_quantity": snapshot["quantity"],
        "cart_total": snapshot["total"],
        "shipping": shipping,
        "initial_cart": snapshot,
    }


@require_GET
@never_cache
@ensure_csrf_cookie
def catalog(request):
    context = store_context(request)
    context["products"] = context["all_products"]
    context["json_ld"] = build_catalog_json_ld(context["all_products"])
    return render(request, "store_catalog.html", context)


@require_GET
@never_cache
@ensure_csrf_cookie
def detail(request, product_id):
    context = store_context(request)
    card = context["product_map"].get(product_id)
    if card is None:
        if context["catalog_unavailable"]:
            return render(request, "store_detail.html", context, status=503)
        raise Http404("상품을 찾을 수 없습니다.")
    context["product"] = card
    context["current_qty"] = next(
        (line["quantity"] for line in context["cart_lines"] if line["product_id"] == product_id),
        0,
    )
    context["json_ld"] = serialize_json_ld(build_product_schema(card))
    return render(request, "store_detail.html", context)


@require_GET
@never_cache
@ensure_csrf_cookie
def cart(request):
    context = store_context(request)
    context["lines"] = context["cart_lines"]
    context["total"] = context["cart_total"]
    return render(request, "store_cart.html", context)
