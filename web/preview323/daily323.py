"""Select evidence from one immutable release using the trusted replay clock."""
from bisect import bisect_left
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
import gzip
import hashlib
import json
import logging
from pathlib import Path

from chat_conditions import behavior_evidence


async def read_clock(client):
    if client is None:
        return None
    if client.connection_pool.connection_kwargs.get("db", 0) != 0:
        raise ValueError("Replay clock requires DB 0")
    fields = await client.hmget("rec:clock:current", "status", "replay_run_id", "replay_time_utc")
    status, run, raw = (v.decode() if isinstance(v, bytes) else v for v in fields)
    if status not in ("operator_paused", "waiting_daily_batch", "replaying") or not run:
        return None
    at = datetime.fromisoformat(raw or "")
    if at.utcoffset() is None:
        raise ValueError("UTC offset required")
    return run, at.astimezone(timezone.utc)


def verified(path, digest):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Invalid chat artifact digest")
    return json.loads(gzip.decompress(data))


@lru_cache(maxsize=2)
def load_day(path, digest):
    return verified(path, digest)


def day_stats(root, at):
    day = (at - timedelta(microseconds=1)).date()
    name = f"{day}.json.gz"
    try:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf8"))
        if name not in manifest or not (root / name).is_file():
            return None, {}
        record = load_day(root / name, manifest[name])
        info = record["info"]
        cutoff = datetime.fromisoformat(info["cutoff_utc"])
        if cutoff != datetime.combine(day, datetime.min.time(), timezone.utc):
            raise ValueError("Wrong UTC boundary")
        if info["minimum_exclusive"] != 30 or info["window_days"] != 7 or not info["version"]:
            raise ValueError("Wrong behavior contract")
        return info, record["stats"]
    except (KeyError, TypeError, OSError, ValueError, EOFError):
        logging.getLogger(__name__).warning("Ignoring invalid daily evidence for %s", day)
        return None, {}


class Catalog:
    def __init__(self, root):
        self.root = Path(root)
        manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf8"))
        rows = verified(self.root / "catalog.json.gz", manifest["catalog.json.gz"])
        self.entries = []
        for row in rows:
            changes = row.pop("changes")
            times = [datetime.fromisoformat(c[0]) for c in changes]
            row["tags"] = {s.replace(": ", "=", 1) for s in row["attrs"].split(", ")}
            self.entries.append((row, times, changes))

    def select(self, at, *, allow_stats=True):
        if at.utcoffset() is None:
            raise ValueError("UTC offset required")
        at = at.astimezone(timezone.utc)
        info, stats = day_stats(self.root, at) if allow_stats else (None, {})
        rows = []
        for product, times, changes in self.entries:
            pos = bisect_left(times, at)
            if not pos:
                continue
            observed, price, brand, code = changes[pos-1]
            p = dict(product, observed=observed, price=price, amount=Decimal(price), brand=brand,
                     code=code, buyers=0, sales=None, viewed_sessions=0, view_to_purchase=None,
                     source_version=None, cutoff_utc=None)
            if p["id"] in stats:
                buyers, sales, n, rate = stats[p["id"]]
                evidence = behavior_evidence(dict(buyers=buyers, sales=sales, viewed_sessions=n,
                    view_to_purchase=rate, cutoff_utc=info["cutoff_utc"], source_version=info["version"]), at)
                if evidence:
                    p.update(evidence, daily_rate=True)
            rows.append(p)
        return rows, info
