"""Toss test checkout. Keep approval independent from Kafka delivery."""
import base64
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
import json
import os
from time import monotonic

from django.conf import settings
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from redis.exceptions import RedisError

from . import coupon_wallet, purchase
from .models import TestPaymentOrder
from .projection import redis_client
from .replay_clock import ReplayClock
from .views import api_error, guest_id


def enabled():
    return getattr(settings, "TOSS_ENABLED", os.getenv("TOSS_ENABLED", "0") == "1")


FIXED_KRW_PER_USD = 1400


class Declined(Exception):
    pass


def credentials():
    client = os.getenv("TOSS_CLIENT_KEY", "")
    secret = os.getenv("TOSS_SECRET_KEY", "")
    if not client.startswith("test_ck_") or not secret.startswith("test_sk_"):
        raise purchase.PurchaseError("테스트 결제 설정을 확인해 주세요.", 503)
    return client, secret


def approve(order, payment_key):
    secret = credentials()[1]
    auth = base64.b64encode((secret + ":").encode()).decode()
    body = dict(orderId=str(order.pk), paymentKey=payment_key, amount=order.amount)
    conn = HTTPSConnection("api.tosspayments.com", timeout=8)
    try:
        conn.request("POST", "/v1/payments/confirm", json.dumps(body).encode(), {
            "Authorization": "Basic " + auth, "Content-Type": "application/json",
            "Idempotency-Key": str(order.pk),
        })
        response = conn.getresponse()
        result = json.loads(response.read())
    finally:
        conn.close()
    if response.status >= 500 or response.status in (408, 409, 429):
        raise OSError("Approval status unknown")
    if response.status != 200:
        raise Declined
    expected = dict(orderId=str(order.pk), paymentKey=payment_key, totalAmount=order.amount,
                    currency="KRW", status="DONE")
    if not isinstance(result, dict) or any(result.get(k) != v for k, v in expected.items()):
        raise OSError("Unverified approval")


def quote(bundle, grant):
    subtotal = sum(Decimal(str(i["card"]["price"])) * i["quantity"] for i in bundle["items"])
    reduction = coupon_wallet.discount(subtotal, grant.percent) if grant else Decimal(0)
    amount = int(((subtotal - reduction) * FIXED_KRW_PER_USD).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if amount <= 0 or amount > 999999999:
        raise purchase.PurchaseError("결제 금액을 확인해 주세요.", 422)
    bundle["order"]["grant_id"] = grant.pk if grant else None
    return amount


def check_active(guest, grant, payload):
    orders = TestPaymentOrder.objects.filter(status__in=["pending", "confirming", "paid"])
    if grant:
        from django.db.models import Q
        orders = orders.filter(Q(cart_id=guest) | Q(details__bundle__order__grant_id=grant.pk))
    else:
        orders = orders.filter(cart_id=guest)
    orders.filter(status="pending", created_at__lte=timezone.now()-timedelta(minutes=10)).update(status="expired")
    # A closed tab cannot notify us. Retire only this browser's unclaimed order.
    # The conditional UPDATE serializes with claim()'s row lock. A later error
    # in begin() rolls this change back along with the replacement order.
    orders.filter(cart_id=guest, status="pending", key_hash="",
                  details__original___owner=payload["_owner"],
                  details__original__raw_session_id=payload["raw_session_id"]).update(status="superseded")
    if orders.exists():
        raise purchase.PurchaseError("진행 중인 결제를 먼저 확인해 주세요.", 409)


@transaction.atomic
def begin(payload, guest, clock, user_id, topic):
    credentials()
    owner = payload["_owner"]
    coupon_wallet._lock(owner, clock.run_id)
    coupon_wallet._lock(str(guest), None)
    existing = TestPaymentOrder.objects.filter(pk=payload["checkout_id"]).first()
    if existing:
        if existing.cart_id != guest or existing.details["original"] != payload:
            raise purchase.PurchaseError("다른 주문에 사용한 번호입니다.", 409)
        return existing
    grant = coupon_wallet.active(owner, clock.run_id, clock.at)
    check_active(guest, grant, payload)
    original = payload.copy()
    bundle = purchase.prepare(payload, guest, user_id, clock, None, None, None, monotonic()+3,
                              publish=topic is not None)
    if not isinstance(bundle, dict):
        raise purchase.PurchaseError("이미 처리된 주문입니다.", 409)
    amount = quote(bundle, grant)
    details = dict(original=original, payload=payload, bundle=bundle, user=user_id, topic=topic,
                   clock_status=clock.status)
    return TestPaymentOrder.objects.create(checkout_id=payload["checkout_id"], cart_id=guest,
                                           amount=amount, rate=FIXED_KRW_PER_USD, details=details)


def start_if_enabled(payload, guest, clock, user_id, topic):
    if not enabled():
        return None
    try:
        order = begin(payload, guest, clock, user_id, topic)
    except purchase.PurchaseError as exc:
        return api_error(str(exc), exc.status)
    return JsonResponse({"payment_url": reverse("pay-window", args=[order.pk])})


def owned(request, checkout_id, lock=False):
    if not enabled():
        raise Http404
    query = TestPaymentOrder.objects
    if lock:
        query = query.select_for_update()
    order = get_object_or_404(query, pk=checkout_id, cart_id=guest_id(request))
    payload = order.details["payload"]
    raw = "web-" + request.COOKIES.get("web_session_id", "")
    if raw != payload["raw_session_id"] or coupon_wallet.owner_key(request, raw) != payload["_owner"]:
        raise Http404
    return order


def back(order):
    payload = order.details["payload"]
    if payload["mode"] == "cart":
        return redirect("store-cart")
    return redirect("store-product", product_id=payload["items"][0]["product_id"])


def expired(order):
    return timezone.now() >= order.created_at + timedelta(minutes=10)


def payment_url(request, name, order):
    path = reverse(name, args=[order.pk])
    origin = settings.PAYMENT_PUBLIC_ORIGIN
    if origin and origin == "https://" + request.get_host().lower():
        return origin + path
    return request.build_absolute_uri(path)


@never_cache
@require_GET
def window(request, checkout_id):
    order = owned(request, checkout_id)
    if order.status == "done":
        return redirect("store-complete", checkout_id=order.pk)
    if order.status == "paid":
        return retry(request, order)
    if order.status != "pending" or expired(order):
        return back(order)
    params = dict(method="CARD", amount={"currency": "KRW", "value": order.amount},
                  orderName="쇼핑몰 테스트 구매", orderId=str(order.pk),
                  successUrl=payment_url(request, "pay-return", order),
                  failUrl=payment_url(request, "pay-fail", order))
    return render(request, "payment.html", dict(order=order, params=params, client=credentials()[0]))


@never_cache
@require_GET
def returned(request, checkout_id):
    order = owned(request, checkout_id)
    data = request.GET
    if data.get("orderId") != str(order.pk) or data.get("amount") != str(order.amount):
        return HttpResponseBadRequest("주문 금액 또는 번호가 다릅니다.")
    return render(request, "payment.html", dict(order=order, callback=True, params=data.dict()))


@never_cache
@transaction.atomic
def failed(request, checkout_id):
    order = owned(request, checkout_id, True)
    if order.status == "pending":
        order.status = "failed"
        order.save(update_fields=["status"])
    return back(order)


def retry(request, order):
    return render(request, "payment.html", dict(order=order, retry=True, params=request.POST.dict()), status=503)


@transaction.atomic
def claim(request, checkout_id):
    order = owned(request, checkout_id, True)
    data = request.POST
    if data.get("orderId") != str(order.pk) or data.get("amount") != str(order.amount):
        return HttpResponseBadRequest("주문 금액 또는 번호가 다릅니다.")
    if order.status in ("done", "paid"):
        return None
    if order.status == "confirming" and expired(order):
        return JsonResponse({"error": "승인 상태 확인이 필요합니다. 중복 결제를 피하려면 주문 번호를 문의해 주세요."}, status=409)
    if order.status not in ("pending", "confirming") or expired(order):
        return back(order)
    key = data.get("paymentKey", "")
    fingerprint = sha256(key.encode()).hexdigest()
    if not key or len(key) > 200 or order.key_hash and fingerprint != order.key_hash:
        return HttpResponseBadRequest("결제 식별자를 확인해 주세요.")
    order.status = "confirming"
    order.key_hash = fingerprint
    order.save(update_fields=["status", "key_hash"])
    return None


@transaction.atomic
def confirm(request, checkout_id):
    order = owned(request, checkout_id, True)
    if order.status != "confirming":
        return None
    try:
        approve(order, request.POST["paymentKey"])
    except Declined:
        order.status = "failed"
        order.save(update_fields=["status"])
        return back(order)
    except (OSError, ValueError, HTTPException, purchase.PurchaseError):
        return retry(request, order)
    order.status = "paid"
    order.save(update_fields=["status"])
    return None


def deliver(request, checkout_id):
    order = owned(request, checkout_id)
    if order.status == "done":
        return redirect("store-complete", checkout_id=order.pk)
    if order.status != "paid":
        return back(order)
    with transaction.atomic():
        locked = owned(request, checkout_id, True)
        if locked.status == "done":
            return redirect("store-complete", checkout_id=locked.pk)
        now = timezone.now()
        if locked.details.get("sending_until", 0) > now.timestamp():
            return retry(request, locked)
        locked.details["sending_until"] = now.timestamp() + 60
        locked.save(update_fields=["details"])
    info = order.details
    terms = info["bundle"]["order"]
    clock = ReplayClock(info["clock_status"], terms["run"], datetime.fromisoformat(terms["at"]))
    payload = dict(info["payload"], _approved_bundle=json.dumps(info["bundle"]))
    try:
        response = purchase.publish_purchase(payload, info["user"], order.cart_id, clock, info["topic"],
                                             redis_client(), monotonic()+10)
    except RedisError:
        response = None
    if response is None or response.status_code != 200:
        info.pop("sending_until", None)
        order.save(update_fields=["details"])
        return retry(request, order)
    order.status = "done"
    order.save(update_fields=["status"])
    return redirect("store-complete", checkout_id=order.pk)


@never_cache
@require_POST
def finish(request, checkout_id):
    return claim(request, checkout_id) or confirm(request, checkout_id) or deliver(request, checkout_id)
