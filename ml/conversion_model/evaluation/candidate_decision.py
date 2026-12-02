"""Record the offline comparison that precedes service validation."""

from datetime import timedelta
from math import isclose, isfinite

from ml.conversion_model.models.logistic.features import utc_datetime


MIN_VISITS_PER_LABEL = 100
METRICS = ('average_precision', 'brier_score')
REQUIRED_CANDIDATE_DAYS = 3


def normalize_score(value):
    # Only roundoff near the endpoints is clamped; real range errors remain invalid.
    if type(value) in (int, float) and isfinite(value) and -1e-12 <= value <= 1 + 1e-12:
        return min(1., max(0., value))
    return value


def valid_score(value):
    value = normalize_score(value)
    return type(value) in (int, float) and isfinite(value) and 0 <= value <= 1


def initial_beats_cart(group):
    models = group['models']
    current, cart = models['current'], models['cart']
    return (all(valid_score(m[key]) for m in (current, cart) for key in METRICS)
            and current['average_precision'] > cart['average_precision']
            and current['brier_score'] <= cart['brier_score'])


def candidate_window_issue(period_utc, days_with_data):
    if not isinstance(period_utc, list) or len(period_utc) != 2:
        return 'candidate_window_not_three_days'
    try:
        start, end = map(utc_datetime, period_utc)
    except ValueError:
        return 'candidate_window_not_three_days'
    if end - start != timedelta(days=REQUIRED_CANDIDATE_DAYS):
        return 'candidate_window_not_three_days'
    if type(days_with_data) is not int or days_with_data != REQUIRED_CANDIDATE_DAYS:
        return 'candidate_window_missing_data_days'
    return None


def paired_ap_bounds(interval):
    if not isinstance(interval, dict):
        return None
    bounds = interval.get('average_precision_delta_ci95')
    if (any(type(interval.get(key)) is not int or interval[key] < 2 for key in ('users', 'samples'))
            or not isinstance(bounds, (list, tuple)) or len(bounds) != 2
            or not all(type(bound) in (int, float) and isfinite(bound) for bound in bounds)
            or not -1 <= bounds[0] <= bounds[1] <= 1):
        return None
    return bounds


def decision_record(group, interval, *, current_key, candidate_key, model_versions, evaluation_period_utc,
                    thresholds=None, minimum_visits_per_label=MIN_VISITS_PER_LABEL):
    if type(minimum_visits_per_label) is not int or minimum_visits_per_label < 1:
        raise ValueError('Invalid minimum confirmed visits per label')
    current, candidate = ({m: normalize_score(group['models'][key][m]) for m in METRICS}
                          for key in (current_key, candidate_key))
    scores = {metric: {'current': current[metric], 'candidate': candidate[metric]} for metric in METRICS}
    counts = {key: group[key] for key in ('rows', 'purchase_visits', 'nonpurchase_visits')}
    ap_interval = paired_ap_bounds(interval)
    minimum_ap, brier_tolerance = (0, 0) if thresholds is None else validate_thresholds(thresholds)

    if (any(type(value) is not int or value < 0 for value in counts.values())
            or counts['purchase_visits'] + counts['nonpurchase_visits'] > counts['rows']
            or min(counts['purchase_visits'], counts['nonpurchase_visits']) < minimum_visits_per_label):
        status, reason = 'insufficient_data', 'too_few_labeled_visits'
    elif any(not valid_score(value) for pair in scores.values() for value in pair.values()):
        status, reason = 'insufficient_data', 'unavailable_metrics'
    elif candidate['average_precision'] <= current['average_precision']:
        status, reason = 'keep_current_metrics', 'average_precision_did_not_improve'
    elif not reaches(candidate['average_precision'] - current['average_precision'], minimum_ap):
        status, reason = 'keep_current_metrics', 'average_precision_below_minimum_gain'
    elif (candidate['brier_score'] > current['brier_score'] if thresholds is None
          else not reaches(brier_tolerance, candidate['brier_score'] - current['brier_score'])):
        status, reason = 'keep_current_metrics', 'brier_score_increased'
    elif ap_interval is None:
        status, reason = 'keep_current_uncertainty', 'average_precision_interval_unavailable'
    elif ap_interval[0] <= 0:
        status, reason = 'keep_current_uncertainty', 'average_precision_interval_includes_non_improvement'
    else:
        status, reason = 'eligible_for_team_validation', 'offline_metrics_passed'

    return {
        'status': status, 'reason': reason,
        'next_action': 'team_validation' if status == 'eligible_for_team_validation' else 'keep_current',
        'model_versions': model_versions, 'evaluation_period_utc': evaluation_period_utc,
        'counts': counts, 'minimum_confirmed_visits_per_label': minimum_visits_per_label,
        'scores': scores, 'candidate_minus_current_intervals': interval,
        **({'thresholds': thresholds} if thresholds is not None else {}),
    }


def reaches(value, threshold):
    return value >= threshold or isclose(value, threshold, rel_tol=0, abs_tol=1e-15)


def validate_thresholds(thresholds):
    if not isinstance(thresholds, dict):
        raise ValueError('Provide approved min_ap_gain and max_brier_increase')
    minimum_ap = thresholds.get('min_ap_gain')
    brier_tolerance = thresholds.get('max_brier_increase')
    if (type(minimum_ap) not in (int, float) or not 0 < minimum_ap <= 1
            or type(brier_tolerance) not in (int, float) or not 0 <= brier_tolerance <= 1):
        raise ValueError('Provide approved min_ap_gain and max_brier_increase')
    return minimum_ap, brier_tolerance
