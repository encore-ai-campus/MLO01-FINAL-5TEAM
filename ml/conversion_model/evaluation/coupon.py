"""Summarize each session's first prediction within the coupon interval."""

from math import fsum


def first_coupon_indices(rows, probabilities, order, *, session_field, lower, upper):
    first = {}
    for index in order:
        if lower <= probabilities[index] < upper:
            first.setdefault(rows[index][session_field], index)
    return first.values()


def first_coupon_metrics(rows, probabilities, order, *, session_field, session_count, lower, upper):
    first = first_coupon_indices(rows, probabilities, order, session_field=session_field, lower=lower, upper=upper)
    count = len(first)
    purchases = sum(rows[index]['label'] for index in first)
    mean = fsum(probabilities[index] for index in first) / count if count else None
    rate = purchases / count if count else None
    return {
        'eligible_visits': count, 'purchase_visits': purchases,
        'eligible_share': count / session_count if session_count else None,
        'actual_purchase_rate': rate, 'mean_probability': mean,
        'mean_minus_actual': mean - rate if count else None,
    }
