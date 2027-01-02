"""Cross-check local receiver counts against the duration and scheduled rates."""

import json
import sys
from pathlib import Path

if not __debug__ or not sys.argv[1:]:
    raise SystemExit("Run without -O and supply a result stem")
root = Path(__file__).resolve().parent
for name in sys.argv[1:]:
    d = json.loads((root / (name + ".json")).read_text())
    expected = d["plan"]
    got = d["received"]
    inside = d["in_window"]
    print(name)
    for k, count in expected.items():
        print(k, count, got.get(k, 0), inside.get(k, 0))
    print(
        "10s detail/view", [(b.get("detail", 0), b.get("view", 0)) for b in d["by_10s"]]
    )
    if not d["by_10s"]:
        raise ValueError("No receiver intervals")
    assert d["duplicate"] == d["invalid"] == d["active"] == 0
    assert all(got.get(k, 0) == n for k, n in expected.items())
    assert all(
        got.get(k, 0) == expected["homePage"]
        for k in ("popular", "personal", "reflection", "coupon", "impression", "click")
    )
    assert not any(
        v
        for k, v in d["stats"].items()
        if k.startswith(
            (
                "error_",
                "unsent_",
                "behind_",
                "no_slot_",
                "badview",
                "guard_",
                "expired",
                "invalid_",
            )
        )
    )
    assert all(
        abs(inside[k] - expected[k]) <= max(1, expected[k] * 0.001) for k in expected
    )
    assert all(
        abs(b[k] - n) <= n * 0.01
        for b in d["by_10s"]
        for k, n in [("detail", 1900), ("view", 2100)]
    )
    print(
        "PASS: scheduled totals exact, window within 0.1% or one event, 10s primary rates within 1%"
    )
