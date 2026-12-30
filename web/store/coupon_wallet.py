"""Persistent web coupons. All business timestamps use the server replay clock."""
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import os

from django.db import connection, transaction
from django.db.models import Count, Sum

from .models import CheckoutAmount, CouponGrant


def owner_key(request, raw):
    user = getattr(request, "user", None)
    return f"account:{user.pk}" if user and user.is_authenticated else f"browser:{raw}"


def _scope(run):
    return "live" if run is None else "run:" + run


def _lock(owner, run):
    # A missing grant cannot be row-locked. Serialize first issue and purchase across tabs.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [_scope(run) + "|" + owner])


def active(owner, run, at):
    return CouponGrant.objects.filter(
        owner=owner, run=_scope(run), issued_at__lte=at, expires_at__gt=at, order__isnull=True,
    ).order_by("-issued_at").first()


@transaction.atomic
def issue(owner, run, session, at, claim):
    percent = int(os.getenv("STORE_COUPON_PERCENT", "10"))
    hours = 72
    if not 1 <= percent <= 100 or not 1 <= hours <= 8760:
        raise ValueError("Invalid coupon terms")
    _lock(owner, run)
    if active(owner, run, at) or CouponGrant.objects.filter(run=_scope(run), session_id=session).exists():
        return None
    prediction = claim()
    if not prediction:
        return None
    return CouponGrant.objects.create(
        owner=owner, run=_scope(run), session_id=session, prediction_id=prediction,
        issued_at=at, expires_at=at + timedelta(hours=hours), percent=percent,
    )


def discount(amount, percent):
    return min(amount, (Decimal(str(amount)) * percent / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def terms(payload, clock):
    return {"owner": payload.get("_owner", "browser:" + payload["raw_session_id"]),
            "run": clock.run_id, "at": clock.at.isoformat(), "checkout_id": payload["checkout_id"]}


def settle(guest, bundle, *, retry=False):
    # Called inside the same transaction as CartAction, including lost Redis ACK retries.
    order = bundle.get("order")
    if not order:
        return {}
    key = {"cart_id": guest, "checkout_id": order["checkout_id"]}
    if retry:
        result = CheckoutAmount.objects.filter(**key).first()
        if result is None:
            return {}
    else:
        owner, run, at = order["owner"], order["run"], datetime.fromisoformat(order["at"])
        _lock(owner, run)
        if "grant_id" in order:
            grant = CouponGrant.objects.get(pk=order["grant_id"]) if order["grant_id"] else None
        else:
            grant = active(owner, run, at)
        amount = sum(Decimal(str(x["card"].get("price", x["card"].get("source_price")))) * x["quantity"]
                     for x in bundle["items"])
        reduction = discount(amount, grant.percent) if grant else Decimal(0)
        result = CheckoutAmount.objects.create(**key, coupon=grant, purchased_at=at, subtotal=amount,
                                               discount=reduction, total=amount - reduction)
    return {name: format(getattr(result, name), ".2f") for name in ("subtotal", "discount", "total")}


def summary(run):
    return CouponGrant.objects.filter(run=_scope(run)).values_list("session_id").annotate(
        issued=Count("pk"), redeemed=Count("order"), paid=Sum("order__total"),
    ).order_by("session_id")
