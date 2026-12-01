"""Compare paired scores by resampling users."""

import numpy as np


def paired_intervals(rows, left, right, samples=500, *, weights=None):
    """Resample users, preserving visits and actions and pairing both model scores."""
    labels = np.array([int(row['label']) for row in rows])
    users, user_index = np.unique([row['user_id'] for row in rows], return_inverse=True)
    if len(users) < 2:
        return {'users': len(users), 'samples': 0,
                'average_precision_delta_ci95': None, 'brier_score_delta_ci95': None}

    def scorer(probs):
        probs = np.asarray(probs)
        _, buckets = np.unique(-probs, return_inverse=True)
        squared = (probs - labels) ** 2

        def weighted(weights, positive):
            total = np.bincount(buckets, weights=weights)
            bought = np.bincount(buckets, weights=weights * labels)
            seen = total.cumsum()
            precision = np.divide(bought.cumsum(), seen, out=np.zeros_like(seen), where=seen > 0)
            return np.dot(precision, bought) / positive, np.dot(weights, squared) / weights.sum()

        return weighted

    left_score, right_score = scorer(left), scorer(right)
    rng = np.random.default_rng(42)
    differences = []
    base_weights = np.ones(len(rows)) if weights is None else np.asarray(weights)
    for _ in range(samples):
        resampled = rng.integers(len(users), size=len(users))
        sampled_weights = np.bincount(resampled, minlength=len(users))[user_index] * base_weights
        positive = np.dot(sampled_weights, labels)
        if positive > 0 and np.dot(sampled_weights, 1 - labels) > 0:
            differences.append(np.subtract(left_score(sampled_weights, positive), right_score(sampled_weights, positive)))
    ap_bounds, brier_bounds = None, None
    if len(differences) >= 2:
        ap_bounds, brier_bounds = np.quantile(differences, [.025, .975], axis=0).T.tolist()
    return {'users': len(users), 'samples': len(differences),
            'average_precision_delta_ci95': ap_bounds, 'brier_score_delta_ci95': brier_bounds}
