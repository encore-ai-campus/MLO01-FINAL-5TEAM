"""Full price patterns for integer storefront fixtures."""

import re


def amount(value):
    return rf"(?:{value}|{value:,})"


def price_pattern(price, *, historical=False, rate=None):
    choices = []
    if historical:
        choices.append(rf"\$\s*{amount(price)}")
    if not historical or rate:
        won = price * rate if historical else price
        choices.append(rf"{amount(won)}\s*원")
    return re.compile(r"^\s*(?:" + "|".join(choices) + r")\s*$")
