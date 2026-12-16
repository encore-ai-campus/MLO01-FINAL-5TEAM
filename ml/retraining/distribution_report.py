"""Read the raw-event distribution handoff in memory. Never read control rows as observations."""
import csv
from datetime import date, timedelta
from io import BytesIO, StringIO
import math
import re
from zipfile import BadZipFile, ZipFile


FEATURES = ("price", "brand", "category", "event_type", "event_hour_utc")
FIELDS = ("psi", "js_bits", "total_variation", "missing_rate_increase", "unseen_rate")
# Data handoff thresholds (warning, critical), independent of T-DRIFT-01.
LIMITS = {"psi": (.10, .25), "js_bits": (.05, .10),
          "missing_rate_increase": (.05, .10), "unseen_rate": (.05, .20)}


def _text(archive, name):
    path = "02_handoff/" + name
    if archive.namelist().count(path) != 1 or archive.getinfo(path).file_size > 1024 * 1024:
        raise ValueError(f"Missing, duplicate or oversized distribution file: {name}")
    return archive.read(path).decode("utf-8-sig")


def _metric(field, raw, feature):
    if field == "unseen_rate" and feature == "price" and raw == "":
        return None
    if not raw:
        raise ValueError(f"Missing distribution metric: {field}")
    value = float(raw)
    if not math.isfinite(value) or value < 0 or (field != "psi" and value > 1):
        raise ValueError(f"Invalid distribution metric: {field}")
    return value


def read_distribution_zip(raw):
    """Bind the daily table to the run and inclusive November dates stated in the handoff."""
    try:
        with ZipFile(BytesIO(raw)) as archive:
            note = _text(archive, "02-05.md")
            table = _text(archive, "02-drift.csv")
    except BadZipFile as exc:
        raise ValueError("Corrupt distribution archive") from exc
    runs = re.findall(r"^실행 `([\w-]+)` · 11월 (\d+)~(\d+)일 UTC\b", note, re.MULTILINE)
    if len(runs) != 1:
        raise ValueError("Expected one distribution replay and date range")
    replay, first, last = runs[0]
    start = date(2019, 11, int(first))
    end = date(2019, 11, int(last)) + timedelta(days=1)
    rows = csv.DictReader(StringIO(table, newline=""))
    if rows.fieldnames != ["day_utc", "feature", *FIELDS] or start >= end:
        raise ValueError("Invalid distribution columns or interval")
    seen, observations = set(), []
    for row in rows:
        day, feature = date.fromisoformat(row["day_utc"]), row["feature"]
        if (None in row or not start <= day < end or feature not in FEATURES
                or (day, feature) in seen):
            raise ValueError("Unexpected or duplicate distribution observation")
        seen.add((day, feature))
        values = {k: _metric(k, row[k], feature) for k in FIELDS}
        alerts = {k: "critical" if values[k] >= high else "warning"
                  for k, (low, high) in LIMITS.items() if values[k] is not None and values[k] >= low}
        observations.append({"day_utc": day.isoformat(), "feature": feature, **values, "alerts": alerts})
    if len(seen) != (end - start).days * len(FEATURES):
        raise ValueError("Incomplete distribution coverage")
    return {"replay_run_id": replay, "period_utc": [f"{d}T00:00:00Z" for d in (start, end)],
            "metrics": {"scope": "raw_events", "thresholds": dict(LIMITS), "observations": observations}}
