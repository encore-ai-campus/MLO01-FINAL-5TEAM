"""Serve verified popularity cards from memory when recommendation storage is unavailable.

The image base uses the team's REES46_2pct_2019-Oct-Dec.zip October sample,
unique purchasers from Oct 25–31 UTC, and the last product metadata before
Nov 1 UTC (event_time, event_seq). Only the resulting product aggregates ship.
"""

import json
import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import chain
from pathlib import Path

from request_bundle import BundleUnavailable


logger = logging.getLogger("uvicorn.error")
BASE_CUTOFF = "2019-11-01T00:00:00Z"
PRODUCT_ID = re.compile(r"(?:0|[1-9][0-9]*)")


def valid_publisher_run(run):
    return isinstance(run, str) and re.fullmatch(r"[A-Za-z0-9_-]+", run) is not None


def utc_time(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("An aware UTC instant is required")
    return value.astimezone(timezone.utc)


def published_time(record, field):
    # The contract uses *_at and the DE publisher uses *_utc.
    producer_key = "generated_at_utc" if field == "generated" else "data_cutoff_utc"
    values = {record[key] for key in (field + "_at", producer_key) if key in record}
    if len(values) != 1:
        raise ValueError("Missing or conflicting " + field)
    value = values.pop()
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise ValueError("Invalid UTC publication timestamp")
    return value


def version_order(version, cutoff):
    timestamp = utc_time(cutoff)
    if any((timestamp.hour, timestamp.minute, timestamp.second)):
        raise ValueError("Expected UTC midnight cutoff")
    match = re.fullmatch(rf"pop-{timestamp:%Y%m%dT%H%M%SZ}-r([1-9][0-9]*)", version)
    if not match:
        raise ValueError("Version does not match cutoff")
    return timestamp, int(match[1])


def check_ranks(rows, limit):
    if not isinstance(rows, list) or not 1 <= len(rows) <= limit:
        raise ValueError("Invalid popularity ranking size")
    seen = set()
    for position, row in enumerate(rows, start=1):
        product = row["product_id"]
        if not isinstance(product, str) or not PRODUCT_ID.fullmatch(product) or product in seen:
            raise ValueError("Invalid or duplicate popularity product")
        seen.add(product)
        if type(row["rank"]) is not int or row["rank"] != position:
            raise ValueError("Invalid popularity ranking order")
        if type(row["buyer_count"]) is not int or row["buyer_count"] < 1:
            raise ValueError("Invalid buyer count")
        category = row["category_id"]
        if category is not None and (not isinstance(category, str) or not PRODUCT_ID.fullmatch(category)):
            raise ValueError("Invalid category ID")
        if any(row[key] is not None and not isinstance(row[key], str) for key in ("category_code", "brand")):
            raise ValueError("Invalid product metadata")
        price = row["price"]
        if price is not None and (type(price) not in (int, float) or not math.isfinite(price) or price < 0):
            raise ValueError("Invalid product price")


@dataclass(frozen=True)
class PopularitySnapshot:
    run: str
    version: str
    cutoff: str
    digest: str
    overall: list
    categories: dict

    @classmethod
    def load(cls, raw, checksum, run, version, cutoff):
        if sha256(raw).hexdigest() != checksum:
            raise ValueError("Popularity checksum mismatch")
        data = json.loads(raw)
        if (type(data["format_version"]) is not int or data["format_version"] != 2
                or type(data["window_days"]) is not int or data["window_days"] != 7
                or data["replay_run_id"] != run or data["list_version"] != version
                or published_time(data, "data_cutoff") != cutoff
                or not isinstance(data["publish_request_id"], str) or not data["publish_request_id"].strip()):
            raise ValueError("Incompatible popularity list")
        version_order(version, cutoff)
        utc_time(published_time(data, "generated"))
        # The producer reserves the November 1 boundary exclusively for "base".
        if (run == "base") != (cutoff == BASE_CUTOFF):
            raise ValueError("Invalid base cutoff")
        categories = data["by_category"]
        if not isinstance(categories, dict) or any(not key.strip() for key in categories):
            raise ValueError("Invalid category ranks")
        check_ranks(data["overall"], 200)
        for rows in categories.values():
            check_ranks(rows, 50)
        return cls(run, version, cutoff, checksum, data["overall"], categories)


def _category_rows(snapshot, category_key):
    if not isinstance(category_key, str) or not category_key:
        return ()
    if category_key in snapshot.categories:
        return snapshot.categories[category_key]
    prefix = category_key + "."
    matched = []
    seen = set()
    for row in chain(chain.from_iterable(snapshot.categories.values()), snapshot.overall):
        code = row.get("category_code")
        if category_key == "other":
            ok = not code
        elif "." in category_key:
            ok = code == category_key
        else:
            ok = isinstance(code, str) and (code == category_key or code.startswith(prefix))
        if ok and row["product_id"] not in seen:
            seen.add(row["product_id"])
            matched.append(row)
    matched.sort(key=lambda row: (-row["buyer_count"], row["rank"], row["product_id"]))
    return matched


class FallbackPopularity:
    def __init__(self, base):
        self._base = self._current = base
        self.live_run_id = None

    @classmethod
    def from_image(cls):
        path = Path(__file__).with_name("fallback_base.json")
        raw = path.read_bytes()
        checksum = path.with_suffix(".json.sha256").read_text("ascii").strip()
        metadata = json.loads(raw)
        if not isinstance(metadata, dict) or not isinstance(metadata.get("list_version"), str):
            raise ValueError("Missing base list version")
        return cls(PopularitySnapshot.load(raw, checksum, "base", metadata["list_version"], BASE_CUTOFF))

    def snapshot_for(self, run, replay_at):
        current = self._current
        if run is None and replay_at is None:
            # An in-flight replay poll can finish after the switch to live.
            live_run_id = self.live_run_id
            return current if live_run_id is None or current.run == live_run_id else self._base
        if run is None or run != current.run or replay_at is None:
            return self._base
        try:
            return current if utc_time(current.cutoff) <= utc_time(replay_at) else self._base
        except (ValueError, TypeError):
            return self._base

    def retain_eligible(self, run, replay_at, *, live):
        if not live:
            self._current = self.snapshot_for(run, replay_at)
        elif self._current.run != run:
            self._current = self._base

    def refresh(self, read_object, replay_run_id, replay_at=None, *, live=False, manifest_json=None):
        """Called by a single background poller. In live mode the run identifies the publisher.

        When the clock cannot be read, the caller skips the poll to retain its
        last good state. An explicit replay requires a valid as-of timestamp.
        """
        if not valid_publisher_run(replay_run_id):
            return False
        self.retain_eligible(replay_run_id, replay_at, live=live)
        try:
            as_of = None if live else utc_time(replay_at)
            root = f"fallback/{replay_run_id}"
            # Only standalone object-store publishers still keep a manifest in the bucket.
            manifest = json.loads(read_object(root + "/manifest.json") if manifest_json is None else manifest_json)
            if manifest["replay_run_id"] != replay_run_id or not isinstance(manifest["versions"], list):
                raise ValueError("Invalid popularity manifest")
            if manifest_json is not None and not isinstance(manifest["days"], dict):
                raise ValueError("Invalid day-close receipts")
            seen_cutoffs = set()
            selected = best_order = None
            for entry in manifest["versions"]:
                cutoff = published_time(entry, "data_cutoff")
                order = version_order(entry["list_version"], cutoff)
                if manifest_json is not None:
                    # Redis commits one release per day. Only S3 permits multiple revisions.
                    if cutoff in seen_cutoffs:
                        raise ValueError("Duplicate day-close cutoff")
                    seen_cutoffs.add(cutoff)
                if (as_of is None or order[0] <= as_of) and (best_order is None or order > best_order):
                    selected, best_order = entry, order
            current = self._current
            if manifest_json is not None and current.run == replay_run_id and (
                selected is None or best_order < version_order(current.version, current.cutoff)
            ):
                # A stale Redis snapshot must not roll back a still-eligible publication.
                raise ValueError("Day-close manifest precedes the current publication")
            if selected is None:
                self._current = self._base
                return True
            version = selected["list_version"]
            cutoff = published_time(selected, "data_cutoff")
            key = f"{root}/{version}/popular.json"
            checksum = selected["sha256"]
            if selected["key"] != key or not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum):
                raise ValueError("Invalid popularity object identity")
            if "days" in manifest:
                # The release for a UTC day closes at midnight on the following day.
                day = (best_order[0].date() - timedelta(days=1)).isoformat()
                if manifest["days"][day]["fallback_sha256"] != checksum:
                    raise ValueError("Day-close receipt and popularity manifest disagree")
            if (current.run, current.version) == (replay_run_id, version):
                if current.digest != checksum:
                    raise ValueError("A published popularity version changed")
                return True
            if read_object(key + ".sha256").decode("ascii").strip() != checksum:
                raise ValueError("Popularity manifest and checksum file disagree")
            self._current = PopularitySnapshot.load(read_object(key), checksum, replay_run_id, version, cutoff)
            logger.info("fallback_publication_loaded replay_run_id=%s list_version=%s data_cutoff_at=%s",
                        replay_run_id, version, cutoff)
            return True
        except (BundleUnavailable, OSError, ValueError, TypeError, KeyError, OverflowError) as error:
            logger.warning("fallback_refresh_failed error=%s", type(error).__name__)
            return False

    def recommend(self, request_id, *, category_key=None, current_product_id=None,
                  excluded_ids=(), limit=10, replay_run_id=None, replay_at=None):
        snapshot = self.snapshot_for(replay_run_id, replay_at)
        if isinstance(excluded_ids, (str, int)):
            excluded_ids = (excluded_ids,)
        elif not isinstance(excluded_ids, (tuple, list, set, frozenset)):
            excluded_ids = ()
        excluded = {str(product_id) for product_id in excluded_ids if type(product_id) in (str, int)}
        if type(current_product_id) in (str, int):
            excluded.add(str(current_product_id))
        if type(limit) is not int or limit < 1:
            limit = 10
        items = []
        category_rows = _category_rows(snapshot, category_key)
        for row in chain(category_rows, snapshot.overall):
            if len(items) >= limit:
                break
            product = row["product_id"]
            if product not in excluded:
                excluded.add(product)
                items.append(dict(row, rank=len(items) + 1))
        if not items and snapshot is not self._base:
            # An eligible publication can still contain only excluded products.
            # Retry the verified image base while preserving every exclusion.
            return self.recommend(
                request_id, category_key=category_key, current_product_id=current_product_id,
                excluded_ids=excluded, limit=limit, replay_run_id='base',
            )
        if not items:
            # T-FB-01 requires a nonempty response even when the entire verified
            # base is excluded. Relax exclusions only here, for one card, and
            # still avoid the current product whenever the base has another.
            current = str(current_product_id)
            row = next((row for row in snapshot.overall if row["product_id"] != current),
                       snapshot.overall[0])
            items.append(dict(row, rank=1))
            logger.warning("fallback_exclusions_relaxed request_id=%s excluded_count=%d",
                           request_id, len(excluded))
        return {
            "request_id": str(request_id), "status": "fallback", "is_fallback": True,
            "rec_model_version": snapshot.version, "feature_as_of_at": snapshot.cutoff,
            "recommendations": [item["product_id"] for item in items], "items": items,
        }
