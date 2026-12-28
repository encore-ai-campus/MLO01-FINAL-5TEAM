"""Read the data team's finalized replay predictions. No fitting or label reconstruction."""

from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from math import isfinite
import sqlite3

from ml.conversion_model.evaluation.session_metrics import MIN_PURCHASE_SESSIONS_FOR_AP, PROBABILITY_EDGES


def _instant(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError("Expected a UTC prediction or visit time")
    return value


def _id(row, name):
    value = row.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid purchase {name}")
    return value


def _score(connection, version):
    # Keep millions of rows on disk. One visit has weight one within each model.
    connection.execute("DELETE FROM scored")
    connection.execute("""
        INSERT INTO scored
        SELECT visit, y, p, 1.0 / count(*) OVER (PARTITION BY visit)
        FROM confirmed WHERE version = ? AND NOT boundary
    """, (version,))
    n, positives, visits, buyers = connection.execute("""
        SELECT count(*), sum(y), count(DISTINCT visit),
               count(DISTINCT CASE WHEN y=1 THEN visit END) FROM scored
    """).fetchone()
    ranked = connection.execute("""
        SELECT p, count(*), sum(y), sum(w), sum(w*y), sum(w*(p-y)*(p-y))
        FROM scored GROUP BY p ORDER BY p DESC
    """)
    per_row = per_visit = brier = 0.0
    seen = hits = 0
    weight = weighted_hits = 0.0
    # Equal probabilities are one threshold, including ties across Parquet batches.
    for _, count, positive, mass, positive_mass, loss in ranked:
        seen += count
        hits += positive
        weight += mass
        weighted_hits += positive_mass
        per_row += positive * hits / seen
        per_visit += positive_mass * weighted_hits / weight
        brier += loss
    ap = positives < n and buyers >= MIN_PURCHASE_SESSIONS_FOR_AP
    bands = []
    for lower, upper in zip(PROBABILITY_EDGES, PROBABILITY_EDGES[1:]):
        count, probability, rate = connection.execute("""
            SELECT count(*), avg(p), avg(y) FROM scored
            WHERE p >= ? AND (p < ? OR (p = 1 AND ? = 1))
        """, (lower, upper, upper)).fetchone()
        bands.append({"lower": lower, "upper": upper, "rows": count,
                      "mean_probability": probability, "purchase_rate": rate})
    return {"model_version": version, "prediction_rows": n, "sessions": visits,
            "positive_prediction_rows": positives, "purchase_sessions": buyers,
            "prediction_ap": per_row / positives if ap else None,
            "session_weighted_ap": per_visit / buyers if ap else None,
            "session_weighted_brier": brier / visits, "calibration_per_prediction": bands}


def purchase_report(rows, *, replay_run_id, period):
    """Read one replay's prediction_labels rows. Excluded/pending rows are never negatives."""
    start, end = period
    counts = Counter()
    snapshot = None
    with closing(sqlite3.connect("")) as db:
        db.executescript("""
            CREATE TABLE ids (id TEXT PRIMARY KEY);
            CREATE TABLE confirmed (visit TEXT, user TEXT, version TEXT, y INTEGER, p REAL, purchase TEXT,
                                    closed TEXT, boundary INTEGER);
            CREATE TEMP TABLE scored (visit TEXT, y INTEGER, p REAL, w REAL);
        """)
        for index, row in enumerate(rows):
            if (row["replay_run_id"] != replay_run_id or row["source"] not in ("replay", "web")
                    or row.get("fixture_only", False) is not False):
                raise ValueError("Expected prediction labels from this run only")
            # The Spark export includes a snapshot, the original label export does not.
            current = _id(row, "snapshot_id") if "snapshot_id" in row else None
            if not index:
                snapshot = current
            elif current != snapshot:
                raise ValueError("Mixed prediction label snapshots")
            try:
                db.execute("INSERT INTO ids VALUES (?)", (_id(row, "prediction_id"),))
            except sqlite3.IntegrityError as error:
                raise ValueError("Duplicate prediction_id") from error
            predicted = _instant(row["predicted_at"])
            if not start <= predicted < end:
                raise ValueError("Prediction outside the replay period")
            # The original Parquet has visit_id only. Spark emits the same ID in both columns.
            if "session_id" in row and row["session_id"] != row.get("visit_id"):
                raise ValueError("session_id and visit_id disagree")
            status, y = row["status"], row["label"]
            if row["source"] == "web":
                # The data team's classifier explicitly excludes live traffic in a mixed export.
                if (status != "excluded" or row.get("reason") != "web" or y is not None
                        or row.get("visit_closed_at") is not None
                        or row.get("first_purchase_after_prediction_at") is not None):
                    raise ValueError("Web predictions must be explicitly excluded and unlabeled")
                counts["web_excluded"] += 1
                continue
            if status in ("pending", "excluded"):
                if y is not None or not row.get("reason"):
                    raise ValueError("Nonfinal row requires a reason and no label")
                counts[status] += 1
                continue
            if status != "final" or type(y) is not int or y not in (0, 1) or row.get("reason"):
                raise ValueError("Invalid final label")
            p = row["prediction_probability"]
            if type(p) not in (float, int) or not isfinite(p) or not 0 <= p <= 1:
                raise ValueError("Invalid prediction probability")
            closed = _instant(row["visit_closed_at"])
            purchase = row["first_purchase_after_prediction_at"]
            if (predicted >= closed or bool(y) != (purchase is not None)
                    or y and not predicted < _instant(purchase) < closed):
                raise ValueError("Purchase must be after prediction and inside the same visit")
            # Older exports omit the watermark. It is not the per-label confirmation time.
            if not y and "complete_before_utc" in row and _instant(row["complete_before_utc"]) <= closed:
                raise ValueError("A final negative requires processing past visit closure")
            confirmed = row.get("confirmed_at_utc")
            if confirmed is not None and _instant(confirmed) < closed:
                raise ValueError("Label confirmed before visit closure")
            # Retain all final rows for visit checks, even when a row is too late to score.
            boundary = closed >= end or (confirmed is not None and _instant(confirmed) >= end)
            db.execute("INSERT INTO confirmed VALUES (?,?,?,?,?,?,?,?)",
                       (_id(row, "visit_id"), _id(row, "user_id"), _id(row, "model_version"), y, p,
                        _instant(purchase).isoformat() if y else None, closed.isoformat(), boundary))
            counts["boundary" if boundary else "scored"] += 1
        if db.execute("""
            SELECT 1 FROM confirmed GROUP BY visit
            HAVING min(user) <> max(user) OR min(y) <> max(y) OR min(purchase) <> max(purchase)
                OR min(closed) <> max(closed)
            LIMIT 1
        """).fetchone():
            raise ValueError("Conflicting user, closure, purchase label or first purchase within one visit")
        versions = [r[0] for r in db.execute("SELECT DISTINCT version FROM confirmed WHERE NOT boundary ORDER BY version")]
        return {"counts": dict(counts), "models": [_score(db, version) for version in versions]}
