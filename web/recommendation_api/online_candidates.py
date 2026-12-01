"""Read the catalog and candidate batch features at the pinned feature read time."""

from datetime import datetime

from online_features import OnlineFeatureReadError, read_candidate_features
from serving_tasks import PersonalizationSkipped


_ORDER_COLUMNS = (
    ("observed_at", "source", "event_seq"),
    ("observed_time_utc", "source_file", "source_row"),
)


def _time(value):
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(value)
    if value.utcoffset() is None:
        raise ValueError("Expected a timestamp with a timezone")
    return value


def _candidate_publications(batches, read_at):
    publications = set()
    cutoff = None
    for batch in batches.values():
        if batch is None or _time(batch["available_at"]) >= read_at:
            continue
        as_of = _time(batch["as_of"])
        if as_of > read_at:
            continue
        if cutoff is not None and cutoff != as_of:
            raise PersonalizationSkipped("candidate_batch_changed")
        cutoff = as_of
        publications.add((batch["definition_version"], batch["as_of"], batch["available_at"]))
    return [{"definition_version": version, "as_of": as_of, "available_at": available}
            for version, as_of, available in sorted(publications)]


def _batch_metadata(batch):
    if batch is None:
        return None
    return {key: batch[key] for key in ("definition_version", "as_of", "available_at")}


class CandidateInputs:
    def __init__(self):
        self.order_columns = None

    async def _columns(self, cursor):
        if self.order_columns is None:
            await cursor.execute("""
                SELECT attname FROM pg_catalog.pg_attribute
                WHERE attrelid = to_regclass('catalog.product_history') AND attnum > 0 AND NOT attisdropped
            """)
            present = {row[0] for row in await cursor.fetchall()}
            self.order_columns = next((cols for cols in _ORDER_COLUMNS if present.issuperset(cols)), None)
            if self.order_columns is None:
                raise PersonalizationSkipped("catalog_unavailable")
        return self.order_columns

    async def __call__(self, request, bundle, snapshot, rows):
        state = request.app.state
        read_at = snapshot["feature_read_at"]
        excluded = list(snapshot["excluded_ids"])
        candidate_limit = bundle.assets.policy["candidate_limit"]
        last_product = int(snapshot["current_events"][-1]["product_id"])
        source_ids = {int(row["product_id"]) for row in (*snapshot["current_events"], *snapshot["prior_interest"])}
        async with state.relation_pool.connection() as conn, conn.transaction(), conn.cursor() as cursor:
            # Match the anchor and candidate metadata even if a past observation is inserted mid-request.
            await cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            # Column identifiers come exclusively from the two supported catalog layouts.
            observed, source, sequence = await self._columns(cursor)
            order = f"{observed} DESC, {source} DESC, {sequence} DESC"
            await cursor.execute(f"""
                SELECT COALESCE(NULLIF(category_code, ''), category_id::text)
                FROM catalog.product_history WHERE product_id = %s AND {observed} <= %s
                ORDER BY {order} LIMIT 1
            """, (last_product, read_at))
            anchor = await cursor.fetchone()
            if anchor is None:
                raise PersonalizationSkipped("anchor_product_unavailable")
            if not snapshot.get("category_key"):
                snapshot["category_key"] = anchor[0]
            live = snapshot["replay_status"] == "no_replay"
            publication = state.fallback.snapshot_for(snapshot["replay_run_id"], None if live else read_at)
            popularity_cutoff = publication.cutoff if _time(publication.cutoff) <= read_at else None
            # The overall publication counts distinct buyers per product. Category counts
            # have a different grouping, and DE's generic Redis "popularity" has no unit.
            published = {int(row["product_id"]): row["buyer_count"] for row in publication.overall} if popularity_cutoff else {}
            wanted = source_ids | set(published) | {item for neighbors in rows.values() for item, _ in neighbors}
            await cursor.execute(f"""
                WITH wanted(product_id) AS (
                    SELECT unnest(%s::bigint[])
                    UNION
                    (SELECT DISTINCT product_id FROM catalog.product_history
                     WHERE {observed} <= %s AND NOT (product_id = ANY(%s::bigint[]))
                     ORDER BY product_id LIMIT %s)
                )
                SELECT w.product_id, h.category, h.brand, h.price, h.observed
                FROM wanted w CROSS JOIN LATERAL (
                    SELECT COALESCE(NULLIF(category_code, ''), category_id::text, 'unknown') AS category,
                           COALESCE(NULLIF(brand, ''), 'unknown') AS brand, NULLIF(price, 0) AS price,
                           {observed} AS observed
                    FROM catalog.product_history
                    WHERE product_id = w.product_id AND {observed} <= %s ORDER BY {order} LIMIT 1
                ) h
            """, (list(wanted), read_at, [int(item) for item in excluded], candidate_limit, read_at))
            catalog = {pid: {"category": cat, "brand": brand, "price": price, "as_of": at}
                       for pid, cat, brand, price, at in await cursor.fetchall()}

        try:
            client = state.online_stores[1 if live else 0]
            batches = await read_candidate_features(client, catalog, state.feature_definition_version)
            candidate_batches = _candidate_publications(batches, read_at)
        except (OnlineFeatureReadError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise PersonalizationSkipped("candidate_features_unavailable") from exc
        if candidate_batches and (popularity_cutoff is None or
                                  _time(candidate_batches[0]["as_of"]) != _time(popularity_cutoff)):
            # A warming worker may still have the image's base list for a different week.
            raise PersonalizationSkipped("popularity_batch_mismatch")
        # Keep missing counts absent. The team model applies its documented default.
        snapshot["purchase_popularity"] = {pid: published[pid] for pid in catalog if pid in published}
        snapshot["catalog"] = catalog
        snapshot["feature_as_of_at"] = candidate_batches[0]["as_of"] if candidate_batches else popularity_cutoff
        snapshot["feature_record"] = {
            "feature_revision": snapshot["feature_revision"],
            "feature_read_at": read_at.isoformat(),
            "session": {"as_of": snapshot["as_of"], "available_at": snapshot["available_at"]},
            "processed_position": snapshot["processed_position"],
            "recent_interest": _batch_metadata(snapshot["recent_interest"]),
            "today_interest": {"revisions": (snapshot["today_interest"] or {}).get("revisions", {})},
            "user_batch": _batch_metadata(snapshot["user_batch"]),
            "candidate_batches": candidate_batches,
            "popularity_as_of_at": popularity_cutoff,
        }
