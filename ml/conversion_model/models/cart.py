"""Offline baseline using purchase rates with and without a cart action."""


def cart_rates(rows):
    counts = [0, 0]
    purchases = [0, 0]
    for row in rows:
        index = int(bool(row['cart_count']))
        counts[index] += 1
        purchases[index] += row['label']
    overall = sum(purchases) / len(rows)
    return [positive / count if count else overall for positive, count in zip(purchases, counts, strict=True)]


def predict_cart(rates, rows):
    return [rates[int(bool(row['cart_count']))] for row in rows]
