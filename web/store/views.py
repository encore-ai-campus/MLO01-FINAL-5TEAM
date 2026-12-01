import json
from functools import wraps
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.core.validators import validate_slug
from django.db import DatabaseError, InterfaceError, OperationalError, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .models import CART_QUANTITY_LIMIT, Cart, CartAction, CartLine, Product


GUEST_COOKIE = "local_cart_guest"
GUEST_SALT = "store.guest-cart"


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


@transaction.atomic
def cart_snapshot(cart_id):
    if cart_id is None:
        return summarize_lines([], revision=0)
    revision = Cart.objects.select_for_update().filter(pk=cart_id).values_list("revision", flat=True).first()
    if revision is None:
        return summarize_lines([], revision=0)
    quantities = dict(CartLine.objects.filter(cart_id=cart_id).order_by("pk").values_list(
        "product_id", "quantity",
    ))
    products = Product.objects.filter(catalog_id__in=quantities).order_by("art").values_list(
        "catalog_id", "pk", "price",
    )
    rows = []
    for catalog_id, slug, price in products:
        rows.append((slug, quantities.pop(catalog_id), price))
    # A catalog entry can disappear without deleting the customer's cart line.
    rows.extend((str(catalog_id), count, None) for catalog_id, count in quantities.items())
    return summarize_lines(rows, revision=revision)


def summarize_lines(rows, revision=0):
    items = []
    quantity = 0
    total = 0
    unpriced = 0
    for product_id, count, price in rows:
        items.append({"product_id": product_id, "quantity": count})
        quantity += count
        if price is None:
            unpriced += 1
        else:
            total += count * price
    result = {"items": items, "quantity": quantity, "total": total, "revision": revision}
    if unpriced:
        result["unpriced_items"] = unpriced
    return result


def cart_db_unavailable(error):
    # Read-only transactions and missing table privileges are separate
    # PostgreSQL errors even when the database connection itself is healthy.
    return isinstance(error, (OperationalError, InterfaceError)) or getattr(
        error.__cause__, "sqlstate", None,
    ) in {"25006", "42501"}


def empty_cart_on_outage():
    return {**summarize_lines([]), "unavailable": True}


def api_error(message, status):
    return JsonResponse({"error": message}, status=status)


def csrf_failure(request, reason=""):
    return api_error("요청을 확인할 수 없습니다. 화면을 새로고침한 뒤 다시 시도해 주세요.", 403)


@require_GET
@never_cache
@ensure_csrf_cookie
def cart_detail(request):
    cart_id = establish_guest(request)
    try:
        state = cart_snapshot(cart_id)
    except DatabaseError as error:
        if not cart_db_unavailable(error):
            raise
        state = empty_cart_on_outage()
    return JsonResponse(state)


def parse_json_request(request, required, missing_msg="필수 요청 값을 확인해 주세요."):
    current_guest = guest_id(request)
    if current_guest is None:
        return None, api_error("상점 화면을 다시 열어 장바구니를 시작해 주세요.", 403)
    if request.content_type != "application/json":
        return None, api_error("JSON 형식으로 요청해 주세요.", 415)
    try:
        payload = json.loads(request.body)
    except (ValueError, RecursionError):
        return None, api_error("요청 본문의 JSON 형식을 확인해 주세요.", 400)
    if not isinstance(payload, dict) or payload.keys() != required:
        return None, api_error(missing_msg, 400)
    event_value = payload["event_id"]
    if not isinstance(event_value, str):
        return None, api_error("이벤트 ID 형식을 확인해 주세요.", 400)
    try:
        event_id = UUID(event_value)
    except ValueError:
        return None, api_error("이벤트 ID 형식을 확인해 주세요.", 400)
    return (current_guest, payload, event_id), None


def resolve_product(value):
    """Keep sample URL slugs at the HTTP boundary; store the bigint catalog ID."""
    if isinstance(value, str):
        if len(value) > 50:
            raise ValidationError("invalid product id")
        validate_slug(value)
        known_id = Product.objects.filter(pk=value).values_list("catalog_id", flat=True).first()
        if known_id is not None:
            return known_id, True
        try:
            number = int(value)
        except ValueError:
            raise Product.DoesNotExist from None
        if str(number) != value:
            raise Product.DoesNotExist
    elif type(value) is int:
        number = value
    else:
        raise ValidationError("invalid product id")

    if not -(2**63) <= number < 2**63:
        raise ValidationError("invalid product id")
    return number, Product.objects.filter(catalog_id=number).exists()


def cart_write(view):
    @require_POST
    @wraps(view)
    def guarded(request):
        try:
            return view(request)
        except Product.DoesNotExist:
            return api_error("상품을 찾을 수 없습니다.", 404)
        except ValidationError:
            return api_error("상품 ID 형식을 확인해 주세요.", 400)
        except DatabaseError as error:
            if not cart_db_unavailable(error):
                raise
            return api_error("장바구니를 잠시 변경할 수 없습니다. 잠시 후 다시 시도해 주세요.", 503)
    return guarded


def previous_action(cart, event_id, kind, product_id, target):
    action = CartAction.objects.filter(cart=cart, event_id=event_id).first()
    if action is None:
        return None
    if (action.action_type, action.product_id, action.target_quantity) != (kind, product_id, target):
        return api_error("이미 다른 요청에 사용한 이벤트 ID입니다.", 409)
    return JsonResponse({"cart": cart_snapshot(cart.pk), "replayed": True, "event_id": str(event_id)})


def record_action(cart, event_id, kind, product_id, delta, target):
    CartAction.objects.create(
        cart=cart, event_id=event_id, action_type=kind, product_id=product_id,
        quantity_delta=delta, target_quantity=target, delivery_status="pending", eligible_at=timezone.now(),
    )
    cart.revision += 1
    cart.save(update_fields=["revision", "updated_at"])
    return JsonResponse({"cart": cart_snapshot(cart.pk), "replayed": False, "event_id": str(event_id)})


@transaction.atomic
def change_line(cart_id, event_id, kind, reference, target):
    product_id, listed = resolve_product(reference)
    carts = Cart.objects.select_for_update()
    if listed:
        cart, _ = carts.get_or_create(pk=cart_id)
    else:
        # A numeric ID without product metadata may still have a line or a saved action.
        cart = carts.filter(pk=cart_id).first()
        if cart is None:
            raise Product.DoesNotExist

    replay = previous_action(cart, event_id, kind, product_id, target)
    if replay is not None:
        return replay

    line = CartLine.objects.filter(cart=cart, product_id=product_id).first()
    old_quantity = line.quantity if line else 0
    new_quantity = old_quantity + 1 if kind == "add" else target
    if not listed and (line is None or new_quantity > old_quantity):
        raise Product.DoesNotExist
    if new_quantity > CART_QUANTITY_LIMIT:
        return api_error(f"같은 상품은 최대 {CART_QUANTITY_LIMIT}개까지 담을 수 있습니다.", 409)
    if new_quantity == 0:
        if line is not None:
            line.delete()
    elif line is None:
        CartLine.objects.create(cart=cart, product_id=product_id, quantity=new_quantity)
    else:
        line.quantity = new_quantity
        line.save(update_fields=["quantity"])
    return record_action(cart, event_id, kind, product_id, new_quantity - old_quantity, target)


@cart_write
def cart_add(request):
    parsed, err = parse_json_request(
        request, {"product_id", "event_id"}, missing_msg="product_id와 event_id를 함께 보내 주세요.",
    )
    if err is not None:
        return err
    cart_id, payload, event_id = parsed
    return change_line(cart_id, event_id, "add", payload["product_id"], None)


@cart_write
def cart_update(request):
    parsed, err = parse_json_request(
        request, {"product_id", "quantity", "event_id"},
        missing_msg="product_id, quantity, event_id를 함께 보내 주세요.",
    )
    if err is not None:
        return err
    cart_id, payload, event_id = parsed
    target = payload["quantity"]
    if type(target) is not int or not 0 <= target <= CART_QUANTITY_LIMIT:
        return api_error(f"수량은 0 이상 {CART_QUANTITY_LIMIT} 이하의 정수로 입력해 주세요.", 400)
    return change_line(cart_id, event_id, "update", payload["product_id"], target)


@cart_write
def cart_remove(request):
    parsed, err = parse_json_request(
        request, {"product_id", "event_id"}, missing_msg="product_id와 event_id를 함께 보내 주세요.",
    )
    if err is not None:
        return err
    cart_id, payload, event_id = parsed
    return change_line(cart_id, event_id, "remove", payload["product_id"], 0)


@cart_write
def cart_clear(request):
    parsed, err = parse_json_request(
        request, {"event_id"}, missing_msg="event_id를 보내 주세요.",
    )
    if err is not None:
        return err
    cart_id, _, event_id = parsed
    with transaction.atomic():
        cart, _ = Cart.objects.select_for_update().get_or_create(pk=cart_id)
        replay = previous_action(cart, event_id, "clear", None, 0)
        if replay is not None:
            return replay
        lines = CartLine.objects.filter(cart=cart)
        old_total = sum(lines.values_list("quantity", flat=True))
        lines.delete()
        return record_action(cart, event_id, "clear", None, -old_total, 0)
