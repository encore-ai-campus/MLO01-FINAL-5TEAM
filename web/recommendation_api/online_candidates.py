"""Read the catalog and candidate batch features at the pinned feature read time."""

import asyncio
from collections import OrderedDict
from datetime import datetime
import os
import random
from time import monotonic
from types import MappingProxyType

from online_features import OnlineFeatureReadError, is_redis_timeout, read_candidate_features
from pg_retry import request_deadline
from serving_tasks import FallbackReason, PersonalizationSkipped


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
            raise PersonalizationSkipped(FallbackReason.CANDIDATE_BATCH_CHANGED)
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
        self._catalog_cache = OrderedDict()
        self._catalog_cache_max = 256
        self._cand_feat_cache = OrderedDict()
        self._cand_feat_cache_max = 256
        self._pub_cache = OrderedDict()
        self._inflight_catalog = {}
        self._inflight_cand_feat = {}
        ttl = float(os.getenv("REC_CATALOG_CACHE_TTL_S", "5.0"))
        self._catalog_cache_ttl = ttl if ttl > 0 else 0.0

    def _lru_get(self, cache, key):
        if self._catalog_cache_ttl <= 0:
            return None
        entry = cache.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if monotonic() >= expires_at:
            cache.pop(key, None)
            return None
        cache.move_to_end(key)
        return value

    def _lru_put(self, cache, max_size, key, value):
        if self._catalog_cache_ttl <= 0:
            return
        # Stagger per-worker expiry slightly to avoid cross-worker cache stampedes.
        ttl = self._catalog_cache_ttl * (0.9 + 0.2 * random.random())
        cache[key] = (monotonic() + ttl, value)
        cache.move_to_end(key)
        while len(cache) > max_size:
            cache.popitem(last=False)

    def _publication_summary(self, publication, read_at):
        cutoff_ok = _time(publication.cutoff) <= read_at
        if not cutoff_ok:
            return None, MappingProxyType({}), frozenset()
        cache_key = (id(publication), publication.run, publication.version, publication.cutoff)
        cached = self._pub_cache.get(cache_key)
        if cached is not None:
            self._pub_cache.move_to_end(cache_key)
            return cached
        published = MappingProxyType({int(row["product_id"]): row["buyer_count"] for row in publication.overall})
        entry = (publication.cutoff, published, frozenset(published.keys()))
        self._pub_cache[cache_key] = entry
        self._pub_cache.move_to_end(cache_key)
        while len(self._pub_cache) > 32:
            self._pub_cache.popitem(last=False)
        return entry

    async def _columns(self, cursor):
        if self.order_columns is None:
            await cursor.execute("""
                SELECT attname FROM pg_catalog.pg_attribute
                WHERE attrelid = to_regclass('catalog.product_history') AND attnum > 0 AND NOT attisdropped
            """)
            present = {row[0] for row in await cursor.fetchall()}
            self.order_columns = next((cols for cols in _ORDER_COLUMNS if present.issuperset(cols)), None)
            if self.order_columns is None:
                raise PersonalizationSkipped(FallbackReason.CATALOG_UNAVAILABLE)
        return self.order_columns

    async def _coalesced(self, inflight, key, factory):
        shared = inflight.get(key)
        if shared is None:
            task = asyncio.create_task(factory())
            shared = {'task': task, 'waiters': 0}
            inflight[key] = shared

            def finished(done):
                if inflight.get(key) is shared:
                    inflight.pop(key, None)
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(finished)
        task = shared['task']
        shared['waiters'] += 1
        try:
            return await asyncio.shield(task)
        finally:
            shared['waiters'] -= 1
            if shared['waiters'] == 0 and not task.done():
                # Keep shared work alive for other requests, never without a waiter.
                task.cancel()
                if inflight.get(key) is shared:
                    inflight.pop(key, None)

    async def __call__(self, request, bundle, snapshot, rows):
        deadline = request_deadline(request, getattr(request.app.state, 'request_timeout', 4.5))
        # Each waiter owns its deadline; shared work remains valid for other waiters.
        async with asyncio.timeout_at(deadline):
            return await self._read(request, bundle, snapshot, rows)

    async def _read(self, request, bundle, snapshot, rows):
        state = request.app.state
        read_at = snapshot["feature_read_at"]
        excluded = list(snapshot["excluded_ids"])
        candidate_limit = bundle.assets.policy["candidate_limit"]
        last_product = int(snapshot["current_events"][-1]["product_id"])
        source_ids = {int(row["product_id"]) for row in (*snapshot["current_events"], *snapshot["prior_interest"])}
        live = snapshot["replay_status"] == "no_replay"
        publication = state.fallback.snapshot_for(snapshot["replay_run_id"], None if live else read_at)
        # The overall publication counts distinct buyers per product. Category counts
        # have a different grouping, and DE's generic Redis "popularity" has no unit.
        popularity_cutoff, published, published_ids = self._publication_summary(publication, read_at)
        wanted = source_ids | published_ids | {item for neighbors in rows.values() for item, _ in neighbors}
        read_at_key = read_at.isoformat() if isinstance(read_at, datetime) else str(read_at)
        cache_key = (
            read_at_key,
            last_product,
            tuple(sorted(wanted)),
            tuple(sorted(int(item) for item in excluded)),
            candidate_limit,
        )
        cached = self._lru_get(self._catalog_cache, cache_key)
        if cached is not None:
            anchor_category, catalog, catalog_keys = cached
            if not snapshot.get("category_key"):
                snapshot["category_key"] = anchor_category
        else:
            async def fetch_catalog():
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
                        raise PersonalizationSkipped(FallbackReason.ANCHOR_PRODUCT_UNAVAILABLE)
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
                    frozen_catalog = MappingProxyType({
                        pid: MappingProxyType({"category": cat, "brand": brand, "price": price, "as_of": at})
                        for pid, cat, brand, price, at in await cursor.fetchall()
                    })
                    entry = (anchor[0], frozen_catalog, tuple(sorted(frozen_catalog.keys())))
                self._lru_put(self._catalog_cache, self._catalog_cache_max, cache_key, entry)
                return entry

            anchor_category, catalog, catalog_keys = await self._coalesced(self._inflight_catalog, cache_key, fetch_catalog)
            if not snapshot.get("category_key"):
                snapshot["category_key"] = anchor_category

        feat_key = (
            1 if live else 0,
            snapshot['replay_run_id'],
            snapshot.get('redis_run_id'),
            state.feature_definition_version,
            read_at_key,
            catalog_keys,
        )
        cached_batches = self._lru_get(self._cand_feat_cache, feat_key)
        if cached_batches is not None:
            candidate_batches = [dict(item) for item in cached_batches]
        else:
            async def fetch_cand_features():
                try:
                    client = state.online_stores[1 if live else 0]
                    batches = await read_candidate_features(
                        client, catalog, state.feature_definition_version,
                        replay_run_id=snapshot['replay_run_id'],
                    )
                    parsed = _candidate_publications(batches, read_at)
                except (OnlineFeatureReadError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
                    reason = FallbackReason.REDIS_TIMEOUT if is_redis_timeout(exc) else FallbackReason.CANDIDATE_FEATURES_UNAVAILABLE
                    raise PersonalizationSkipped(reason) from exc
                frozen_batches = tuple(dict(item) for item in parsed)
                self._lru_put(self._cand_feat_cache, self._cand_feat_cache_max, feat_key, frozen_batches)
                return frozen_batches

            candidate_batches = [dict(item) for item in await self._coalesced(self._inflight_cand_feat, feat_key, fetch_cand_features)]
        if candidate_batches and (popularity_cutoff is None or
                                  _time(candidate_batches[0]["as_of"]) != _time(popularity_cutoff)):
            # A warming worker may still have the image's base list for a different week.
            raise PersonalizationSkipped(FallbackReason.POPULARITY_BATCH_MISMATCH)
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
