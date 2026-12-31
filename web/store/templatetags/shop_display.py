"""Display USD catalog prices at the checkout rate."""
from decimal import Decimal, ROUND_HALF_UP

from django import template

from store.payments import FIXED_KRW_PER_USD

register = template.Library()


@register.simple_tag
def usd_rate():
    return str(FIXED_KRW_PER_USD)


@register.filter
def shop_won(amount, unit="$"):
    if amount is None or amount == "":
        return "가격 정보 없음"
    value = Decimal(str(amount))
    if unit in ("$", "USD", "", None):
        value *= FIXED_KRW_PER_USD
    return f"{value.quantize(Decimal(1), rounding=ROUND_HALF_UP):,}원"
