"""Quality audit row construction and stable summaries without Spark dependencies."""
import json
import math
from pathlib import Path


DEFAULT_LIMITS = Path(__file__).with_name('local-limits.json')
DISTRIBUTION_CHECKS = {
    'category_id_null_rate', 'category_code_null_rate', 'brand_null_rate',
    'price_null_rate', 'zero_price_rate', 'session_p99_seconds',
}


def load_distribution_limits(path=DEFAULT_LIMITS):
    """Read the PM-confirmed defaults or a reviewed override; invalid configuration blocks startup."""
    limits = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(limits, dict) or set(limits) != DISTRIBUTION_CHECKS:
        raise ValueError('Configure exactly the six distribution checks')
    for name, rule in limits.items():
        if not isinstance(rule, dict) or set(rule) != {'max', 'severity'}:
            raise ValueError('Every distribution check requires max and severity')
        maximum = rule['max']
        if (type(maximum) not in (int, float) or not math.isfinite(maximum) or maximum < 0
                or name.endswith('_rate') and maximum > 1):
            raise ValueError('Distribution maxima must be finite nonnegative numbers; rates <= 1')
        if rule['severity'] not in {'block', 'warning'}:
            raise ValueError('Distribution severity must be block or warning')
    return limits


def check_row(check_id, metrics, threshold, result, severity='block'):
    return (check_id, json.dumps(metrics, sort_keys=True, default=str), str(threshold), result, severity)


def summarize_checks(rows, elapsed, memory):
    blocking = sorted((r for r in rows if r[3] not in {'pass', 'warning'}), key=lambda r: (r[0], r[3]))
    status = ('execution_error' if any(r[3] == 'execution_error' for r in blocking)
              else 'missing_check' if any(r[3] == 'missing_check' for r in blocking)
              else 'violation' if blocking else 'pass' if rows else 'missing_check')
    return (status, len(rows), len(rows)-len(blocking), len(blocking), round(elapsed, 3), memory,
            '; '.join(r[0] + ':' + r[3] for r in blocking))
