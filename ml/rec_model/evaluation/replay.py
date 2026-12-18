"""Evaluate replay API orders, without treating impressions or fallback as ranked model output."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import timedelta
from decimal import Decimal
import json
import math
import sqlite3

from ml.rec_model.evaluation.comparison import displayed_scores, paired_interval, product_ids
from ml.rec_model.serving_selection import HYBRID, RULES, checksum
from ml.retraining.steps import utc


def _text(row, name):
    value = row.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing recommendation {name}")
    return value


def _key(row, run):
    if (row["source"] != "replay" or row["replay_run_id"] != run
            or row.get("fixture_only", False) is not False):
        raise ValueError("Recommendation source or replay mismatch")
    return _text(row, "request_id")


def _ids(row, key, limit=None):
    values = product_ids(row, key, limit)
    if any(not isinstance(item, str) or not item.strip() for item in values):
        raise ValueError("Expected product identifiers as strings")
    return values


def _truth(db, rows, run):
    db.executescript("""
        CREATE TABLE labels (id TEXT PRIMARY KEY, body TEXT);
        CREATE TABLE requests (id TEXT PRIMARY KEY);
    """)
    for row in rows:
        try:
            db.execute("INSERT INTO labels VALUES (?, ?)",
                       (_key(row, run), json.dumps(row, allow_nan=False)))
        except sqlite3.IntegrityError as exc:
            raise ValueError("Duplicate recommendation truth") from exc


def _result(group, counts):
    n = counts["valid_purchase_requests"]
    fields = {"valid_purchase_requests": n, "normal_requests": counts["normal"],
              "pending": counts["pending"], "excluded": counts["excluded"],
              "without_purchase": counts["without_purchase"], "boundary": counts["boundary"]}
    for key, name in (("recall", "recall_at_10"), ("ndcg", "ndcg_at_10"), ("hit", "hit_at_10")):
        fields[name] = counts[key] / n if n else None
    return {**group, **fields}


def _score(row, label, at, end, group):
    if (label["user_id"] != _text(row, "user_id") or label["session_id"] != _text(row, "session_id")
            or utc(label["request_time_utc"]) != at):
        raise ValueError("Truth belongs to another user, session or request time")
    ranked = _ids(row, "recommendations", 10)
    items = row.get("items")
    if items is not None and (
        not isinstance(items, list) or len(items) != len(ranked)
        or any(not isinstance(item, dict) or item.get("item_id") != product
               or type(item.get("rank")) is not int or item["rank"] != position
               for position, (item, product) in enumerate(zip(items, ranked), 1))
    ):
        raise ValueError("Recommendation items or ranks differ from the returned order")
    group["normal"] += 1
    state = label["status"]
    if state in ("excluded", "pending"):
        if label.get("eligible_purchase_ids") is not None or not label.get("reason"):
            raise ValueError("Unconfirmed truth requires a reason and no labels")
        group[state] += 1
        return
    if state != "final" or label.get("reason"):
        raise ValueError("Invalid recommendation truth status")
    confirmed = utc(label["confirmed_at_utc"])
    if confirmed <= at:
        raise ValueError("Truth must be confirmed after this request")
    truth = frozenset(_ids(label, "eligible_purchase_ids"))
    if confirmed >= end:
        group["boundary"] += 1
        return
    if not truth:
        group["without_purchase"] += 1
    else:
        group.update(displayed_scores(truth, ranked))
        group["valid_purchase_requests"] += 1
    return confirmed


def _orders(row, label, at):
    from reco.pipeline import ranked_items

    query = label.get("baseline_query")
    if (not isinstance(query, dict) or query.get("retriever_version") != row["retriever_version"]
            or query.get("request_id") != row["request_id"] or utc(query["as_of_utc"]) != at):
        raise ValueError("Missing or mismatched baseline context")
    for field, limit in (("items", 100), ("popular", 10)):
        if any(type(item) is not int or item <= 0 for item in product_ids(query, field, limit)):
            raise ValueError("Expected positive numeric product IDs from the team query")
    scores = query.get("cf_scores")
    if (not isinstance(scores, list) or len(scores) != len(query["items"])
            or any(type(s) not in (int, float) or not math.isfinite(s) for s in scores)):
        raise ValueError("Invalid collaborative filtering scores")
    return {"model": row["recommendations"],
            **{mode: list(map(str, ranked_items(query, mode, k=10))) for mode in ("popular", "cf")}}


def _purchase_events(label, at, confirmed, truth, events):
    purchases = label.get("purchases")
    if not isinstance(purchases, list):
        raise ValueError("Missing purchase events")
    products = {}
    for event in purchases:
        event_id = _text(event, "event_id")
        product = _text(event, "product_id")
        when = utc(event["event_time_utc"])
        # The team target builder uses event order, including ties in the UTC clock.
        after = when > at or (when == at and type(label.get("request_order")) is int
                               and type(event.get("order")) is int and event["order"] > label["request_order"])
        if event_id in products or not after or when > confirmed:
            raise ValueError("Duplicate or out-of-window purchase")
        price = event.get("price")
        if price is not None:
            if type(price) not in (int, float) or not math.isfinite(price) or price < 0:
                raise ValueError("Invalid purchase price")
            price = Decimal(str(price))
        identity = (label["user_id"], label["session_id"], product, when, event.get("order"), price)
        if events.setdefault(event_id, identity) != identity:
            raise ValueError("Conflicting purchase records")
        products[event_id] = product
    if set(products.values()) != truth:
        raise ValueError("Purchase products differ from the eligible truth")
    return products


def _amount(event_ids, events):
    prices = [events[key][-1] for key in event_ids]
    return {"matched_purchases": len(prices), "excluded_prices": sum(not p for p in prices),
            "recorded_price_sum": format(sum((p for p in prices if p), Decimal(0)), "f")}


def _compare(rows, hits, events):
    targets = {"recall": 0.20, "ndcg": 0.11}
    table = {}
    for name, records in rows.items():
        result = _amount(hits[name], events)
        for metric, target in targets.items():
            score = sum(r[metric] for r in records) / len(records)
            detail = {"value": score, "meets_target": score >= target}
            if name != "model":
                interval = paired_interval(rows["model"], records, metric, repeats=1000, seed=20261116)
                lower = interval["ci95"][0]
                detail["model_minus_baseline"] = {**interval, "superior": None if lower is None else lower > 0}
            result[metric + "_at_10"] = detail
        table[name] = result
    return table


def recommendation_report(records, labels, *, replay_run_id, period, period_seconds=None, compare_baselines=False):
    """Use a disk-backed join. Track every request even when it cannot be scored."""
    start, end = period
    if type(compare_baselines) is not bool:
        raise ValueError("Expected boolean compare_baselines")
    comparisons = defaultdict(lambda: defaultdict(list))
    hits = defaultdict(lambda: defaultdict(set))
    events = {}
    if period_seconds is not None and (type(period_seconds) is not int or period_seconds <= 0):
        raise ValueError("Expected a positive evaluation window in seconds")
    rankers, retrievers = {}, {}
    totals, groups, windows = Counter(), defaultdict(Counter), defaultdict(Counter)
    with closing(sqlite3.connect("")) as db:
        _truth(db, labels, replay_run_id)
        for row in records:
            key = _key(row, replay_run_id)
            at = utc(row["replay_at"])
            if (row["record_type"] != "replay_recommendation" or row["schema_version"] != "1"
                    or not start <= at < end):
                raise ValueError("Expected the replay generator's record within the requested period")
            try:
                db.execute("INSERT INTO requests VALUES (?)", (key,))
            except sqlite3.IntegrityError as exc:
                raise ValueError("Duplicate replay request") from exc
            value = db.execute("SELECT body FROM labels WHERE id=?", (key,)).fetchone()
            status = row["status"]
            if status == "error" and (row["http_status"] != 200 or row.get("error") is not None):
                totals["error"] += 1
                continue
            if row["http_status"] != 200 or row.get("error") is not None:
                raise ValueError("Inconsistent response status")
            if status == "fallback" and row["is_fallback"] is True:
                totals["fallback"] += 1
                continue
            if status != "ok" or row["is_fallback"] is not False or row.get("fallback_reason"):
                raise ValueError("Inconsistent fallback or normal recommendation")
            if not value:
                raise ValueError("Missing truth status for a normal recommendation")
            version = tuple(_text(row, k) for k in ("rec_model_version", "retriever_version", "ranking_mode"))
            if retrievers.setdefault(version[0], version[1]) != version[1]:
                raise ValueError("Conflicting retriever versions for one recommendation deployment")
            ranker = row.get("ranker_version")
            if version[2] == HYBRID:
                checksum(ranker)
                if rankers.setdefault(version[0], ranker) != ranker:
                    raise ValueError("Conflicting ranker hashes for one recommendation deployment")
            elif version[2] != RULES or ranker is not None:
                raise ValueError("Unexpected deployed ranking mode or ranker")
            totals["normal"] += 1
            scores = Counter()
            label = json.loads(value[0])
            available = _score(row, label, at, end, scores)
            if compare_baselines and scores["valid_purchase_requests"]:
                truth = frozenset(label["eligible_purchase_ids"])
                products = _purchase_events(label, at, available, truth, events)
                common = {"request_id": key, "user": row["user_id"], "has_truth": True,
                          "eligible_purchase_ids": truth}
                for name, order in _orders(row, label, at).items():
                    comparisons[version][name].append({**common, **displayed_scores(truth, order)})
                    hits[version][name].update(k for k, product in products.items() if product in order)
            groups[version].update(scores)
            if period_seconds is not None:
                width = timedelta(seconds=period_seconds)
                left = start + ((at - start) // width) * width
                if left + width <= end:
                    section = windows[version, left]
                    section.update(scores)
                    if available:
                        section["available"] = max(section.get("available", left), available)
        if db.execute("SELECT id FROM labels EXCEPT SELECT id FROM requests LIMIT 1").fetchone():
            raise ValueError("Truth includes requests outside the replay output")

    def identity(version):
        return {"replay_run_id": replay_run_id, "rec_model_version": version[0],
                "retriever_version": version[1], "ranking_mode": version[2]}

    by_window = []
    for (version, left), counts in sorted(windows.items()):
        right = left + timedelta(seconds=period_seconds)
        ready = max(right, counts.get("available", right))
        info = {**identity(version), "start_utc": left.isoformat(), "end_utc": right.isoformat(),
                "available_at_utc": ready.isoformat()}
        by_window.append(_result(info, counts))
    models = []
    for version, counts in sorted(groups.items()):
        result = _result(identity(version), counts)
        if version in comparisons:
            result["comparison"] = _compare(comparisons[version], hits[version], events)
        models.append(result)
    report = {"counts": dict(totals), "models": models, "windows": by_window}
    if compare_baselines:
        if not comparisons:
            raise ValueError("No eligible requests for comparison")
        report["distinct_purchase_totals"] = {
            name: _amount(set().union(*(v[name] for v in hits.values())), events)
            for name in ("model", "popular", "cf")
        }
    return report
