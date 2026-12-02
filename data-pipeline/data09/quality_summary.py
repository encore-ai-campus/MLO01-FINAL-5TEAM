"""Quality audit row construction and stable summaries without Spark dependencies."""
import json


def check_row(check_id, metrics, threshold, result, severity='block'):
    return (check_id, json.dumps(metrics, sort_keys=True, default=str), str(threshold), result, severity)


def summarize_checks(rows, elapsed, memory):
    blocking = sorted((r for r in rows if r[3] not in {'pass', 'warning'}), key=lambda r: (r[0], r[3]))
    status = ('execution_error' if any(r[3] == 'execution_error' for r in blocking)
              else 'missing_check' if any(r[3] == 'missing_check' for r in blocking)
              else 'violation' if blocking else 'pass' if rows else 'missing_check')
    return (status, len(rows), len(rows)-len(blocking), len(blocking), round(elapsed, 3), memory,
            '; '.join(r[0] + ':' + r[3] for r in blocking))
