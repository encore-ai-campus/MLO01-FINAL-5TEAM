"""Link each raw response to an independent request log before summarizing elapsed times."""
from decimal import Decimal

from .scoring import _check_ids


def _keys(value, keys):
    if not isinstance(value, dict) or value.keys() != keys:
        raise ValueError("missing or unexpected comparison fields")


def _span(span, parent=None):
    _keys(span, {"clock", "start_ns", "end_ns"})
    a, b = span["start_ns"], span["end_ns"]
    if type(a) is not int or type(b) is not int or not 0 <= a <= b:
        raise ValueError("invalid timestamps")
    if not isinstance(span["clock"], str) or not span["clock"].strip():
        raise ValueError("missing clock")
    if parent and (parent["clock"] != span["clock"] or a < parent["start_ns"] or b > parent["end_ns"]):
        raise ValueError("different clock or outside run")
    return b - a


def _link(event, receipt, digest, calls):
    _keys(event, {"call_id", "span", "input_sha256", "phase"})
    _keys(receipt, {"call_id", "span", "output"})
    call = event["call_id"]
    if not isinstance(call, str) or not call.strip() or call in calls or call != receipt["call_id"]:
        raise ValueError("invalid call ID")
    calls.add(call)
    if event["input_sha256"] != digest or event["phase"] not in ("cold", "warm"):
        raise ValueError("wrong input or phase")
    _span(receipt["span"])
    if event["span"] != receipt["span"]:
        raise ValueError("timestamps differ from call log")


def _run(run, receipts, inputs, mode, calls):
    _keys(run, {"span", "events"})
    _span(run["span"])
    events = run["events"]
    _keys(events, inputs.keys())
    _keys(receipts, inputs.keys())
    if list(events) != list(inputs) or mode == "single" and list(receipts) != list(inputs):
        raise ValueError("wrong request order")
    rows = {}
    previous = 0
    for key, event in events.items():
        _link(event, receipts[key], inputs[key]["sha256"], calls)
        span = event["span"]
        elapsed = _span(span, run["span"])
        if mode == "single" and previous > span["start_ns"]:
            raise ValueError("overlapping sequential calls")
        previous = span["end_ns"]
        rows[key] = (event["phase"], elapsed, receipts[key]["output"])
    if all(event["span"] == run["span"] for event in events.values()):
        raise ValueError("run duration copied to all requests")
    return rows


def link(trace, receipts, inputs):
    _keys(trace, {"mode", "models"})
    models = trace["models"]
    _check_ids(models)
    _keys(receipts, models.keys())
    if len(models) not in (2, 3, 5) or trace["mode"] not in ("single", "group"):
        raise ValueError("expected two, three or five models and a common mode")
    calls = set()
    data = {k: _run(run, receipts[k], inputs, trace["mode"], calls) for k, run in models.items()}
    phases = {tuple(row[0] for row in rows.values()) for rows in data.values()}
    if len(phases) != 1:
        raise ValueError("inconsistent latency segments")
    return data


def _latency(values):
    if not values:
        return None
    ms = sorted(Decimal(value) / 1_000_000 for value in values)
    n = len(ms)
    median = (ms[(n - 1) // 2] + ms[n // 2]) / 2
    return dict(n=n, median_ms=format(median, "f"), p95_ms=format(ms[(95 * n - 1) // 100], "f"),
                max_ms=format(ms[-1], "f"))


def summarize(rows):
    result = {}
    for part in ("all", "cold", "warm"):
        selected = [(ns, out) for phase, ns, out in rows.values() if part in ("all", phase)]
        result[part] = dict(observed=_latency([ns for ns, _ in selected]),
                            returned=_latency([ns for ns, out in selected if isinstance(out, str)]),
                            timeout_count=sum(out == {"failure": "timeout"} for _, out in selected))
    return result
