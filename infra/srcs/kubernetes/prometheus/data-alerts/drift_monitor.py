"""Offline input-distribution checks with baseline-only bins and vocabulary.

No scheduler, alert sender, training code, or network client is invoked here.
Thresholds are an explicit experimental policy, not team-approved SLOs.
"""
from bisect import bisect_right
from collections import Counter
import math


DEFAULT_POLICY = {
    'min_rows': 1000,
    'smoothing_count': 0.5,
    'psi': {'warning': 0.10, 'critical': 0.25},
    'js_bits': {'warning': 0.05, 'critical': 0.10},
    'missing_rate_increase': {'warning': 0.05, 'critical': 0.10},
    'unseen_rate': {'warning': 0.05, 'critical': 0.20},
}


def validate_policy(policy):
    if type(policy.get('min_rows')) is not int or policy['min_rows'] < 1:
        raise ValueError('min_rows must be a positive integer')
    smoothing = policy.get('smoothing_count')
    if type(smoothing) not in (int, float) or not math.isfinite(smoothing) or smoothing <= 0:
        raise ValueError('smoothing_count must be finite and positive')
    for name in ('psi', 'js_bits', 'missing_rate_increase', 'unseen_rate'):
        value = policy.get(name, {})
        warning, critical = value.get('warning'), value.get('critical')
        if (type(warning) not in (int, float) or type(critical) not in (int, float)
                or not math.isfinite(warning) or not math.isfinite(critical)
                or not 0 < warning < critical):
            raise ValueError(f'Invalid {name} thresholds')
        if name != 'psi' and critical > 1:
            raise ValueError(f'{name} is a fraction')


def numeric(value):
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('Numeric inputs must be finite numbers or None')
    return value


def category(value):
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError('Categorical inputs must be nonempty strings or None')
    return value


def _reference_values(rows, features):
    values = {name: [] if kind == 'numeric' else Counter() for name, kind in features.items()}
    missing = Counter()
    count = 0
    for row in rows:
        count += 1
        for name, kind in features.items():
            value = (numeric if kind == 'numeric' else category)(row[name])
            if value is None:
                missing[name] += 1
            elif kind == 'numeric':
                values[name].append(value)
            else:
                values[name][value] += 1
    if not count:
        raise ValueError('Cannot fit a reference from zero rows')
    return count, values, missing


def _numeric_profile(values, missing, bins):
    values.sort()
    size = len(values)
    edges = sorted({values[min(size - 1, size * i // bins)] for i in range(1, bins)}) if size else []
    histogram = [0] * (len(edges) + 2)
    for value in values:
        histogram[bisect_right(edges, value)] += 1
    histogram[-1] = missing
    return {'edges': edges, 'min': values[0] if size else None,
            'max': values[-1] if size else None, 'counts': histogram}


def _categorical_profile(counts, missing, top_k):
    ordered = sorted(counts, key=lambda label: (-counts[label], label))
    vocabulary = ordered[:top_k]
    other = sum(counts[label] for label in ordered[top_k:])
    return {'vocabulary': vocabulary, 'seen_values': sorted(counts),
            'counts': [counts[label] for label in vocabulary] + [other, missing]}


def fit_reference(rows, features, *, bins=10, top_k=40):
    if not features or any(kind not in ('numeric', 'categorical') for kind in features.values()):
        raise ValueError('Declare each feature numeric or categorical')
    if type(bins) is not int or bins < 2 or type(top_k) is not int or top_k < 1:
        raise ValueError('Invalid bucket sizes')
    count, values, missing = _reference_values(rows, features)
    profile = {'schema_version': 1, 'rows': count, 'features': {}}
    for name, kind in features.items():
        if kind == 'numeric':
            data = _numeric_profile(values[name], missing[name], bins)
        else:
            data = _categorical_profile(values[name], missing[name], top_k)
        profile['features'][name] = {'kind': kind, 'missing': missing[name], **data}
    return profile


def distribution_metrics(left, right, alpha):
    if len(left) != len(right) or not left or not sum(left) or not sum(right):
        raise ValueError('Both histograms must have observations and the same buckets')
    p = [(value+alpha)/(sum(left)+alpha*len(left)) for value in left]
    q = [(value+alpha)/(sum(right)+alpha*len(right)) for value in right]
    midpoint = [(a+b)/2 for a,b in zip(p,q)]
    return {
        'psi': sum((b-a)*math.log(b/a) for a,b in zip(p,q)),
        'js_bits': sum(a*math.log2(a/m)+b*math.log2(b/m) for a,b,m in zip(p,q,midpoint))/2,
        'total_variation': sum(abs(a-b) for a,b in zip(p,q))/2,
    }


def _current_counts(rows, features):
    count = 0
    histograms = {name: [0] * len(feature['counts']) for name, feature in features.items()}
    missing, unseen, below, above = Counter(), Counter(), Counter(), Counter()
    category_indexes = {name: {value: i for i, value in enumerate(feature['vocabulary'])}
                        for name, feature in features.items() if feature['kind'] == 'categorical'}
    known = {name: set(feature['seen_values']) for name, feature in features.items()
             if feature['kind'] == 'categorical'}
    for row in rows:
        count += 1
        for name, feature in features.items():
            value = (numeric if feature['kind'] == 'numeric' else category)(row[name])
            if value is None:
                index = len(histograms[name]) - 1
                missing[name] += 1
            elif feature['kind'] == 'numeric':
                index = bisect_right(feature['edges'], value)
                below[name] += int(feature['min'] is not None and value < feature['min'])
                above[name] += int(feature['max'] is not None and value > feature['max'])
            else:
                index = category_indexes[name].get(value, len(feature['vocabulary']))
                unseen[name] += int(value not in known[name])
            histograms[name][index] += 1
    return count, histograms, missing, unseen, below, above


def _drift_reasons(metrics, rates, policy):
    reasons = []
    for metric, value in {**metrics, **rates}.items():
        if metric not in policy or value is None:
            continue
        if value >= policy[metric]['critical']:
            severity = 'critical'
        elif value >= policy[metric]['warning']:
            severity = 'warning'
        else:
            continue
        reasons.append({'metric': metric, 'value': value, 'severity': severity})
    return reasons


def compare(rows, reference, policy):
    validate_policy(policy)
    if reference.get('schema_version') != 1 or not reference.get('features') or reference.get('rows', 0) < 1:
        raise ValueError('Unsupported or empty reference')
    count, histograms, missing, unseen, below, above = _current_counts(rows, reference['features'])
    enough = count >= policy['min_rows'] and reference['rows'] >= policy['min_rows']
    results = {}
    for name,feature in reference['features'].items():
        baseline_missing = feature['missing']/reference['rows']
        current_missing = missing[name]/count if count else None
        metrics = distribution_metrics(feature['counts'],histograms[name],policy['smoothing_count']) if enough else None
        rates = {'missing_rate_increase': max(0.,current_missing-baseline_missing) if count else None,
                 'unseen_rate': unseen[name]/count if count and feature['kind']=='categorical' else None}
        reasons = _drift_reasons(metrics, rates, policy) if enough else []
        severity = ('critical' if any(r['severity']=='critical' for r in reasons) else
                    'warning' if reasons else None)
        results[name] = {'metrics':metrics,'reference_counts':feature['counts'],
                         'current_counts':histograms[name],'baseline_missing_rate':baseline_missing,
                         'current_missing_rate':current_missing, **rates,
                         'below_reference_min':below[name], 'above_reference_max':above[name],
                         'status':'insufficient_data' if not enough else 'drift' if reasons else 'normal',
                         'severity':severity, 'reasons':reasons}
    return {'reference_rows':reference['rows'], 'current_rows':count, 'policy':policy,
            'policy_status':'local_experimental_not_team_approved',
            'status':'insufficient_data' if not enough else
                     'drift' if any(v['status']=='drift' for v in results.values()) else 'normal',
            'features':results, 'notification_sent':False}
