"""Publish compact, immutable per-day evidence files without shipping raw events."""
import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

import duckdb


def dump(path, value):
    blob = gzip.compress(json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                                    allow_nan=False).encode(), mtime=0)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(blob)
    tmp.replace(path)
    return sha256(blob).hexdigest()


def catalog(db, path, sources):
    data = path.read_text(encoding="utf8").split("=", 1)[1].strip().rstrip(";")
    items = {str(p["id"]): p for p in json.loads(data)}
    db.execute("create table ids as select unnest(?::bigint[]) as product_id", [list(items)])
    # Only keep changes. Resolve same-time updates by source location.
    rows = db.execute("""
        with last_row as (
          select product_id,event_time,price,brand,category_code
          from read_parquet(?) join ids using(product_id)
          qualify row_number() over(partition by product_id,event_time
                   order by source_file desc,source_row desc)=1
        )
        select * from last_row
        qualify lag((price,brand,category_code)) over(partition by product_id order by event_time)
             is distinct from (price,brand,category_code)
        order by product_id,event_time
    """, [sources])
    for pid, at, price, brand, code in rows.fetchall():
        items[str(pid)].setdefault("changes", []).append(
            (at.isoformat(), str(price or 0), brand or "", code))
    for p in items.values():
        p.pop("price", None)
    return [p for p in items.values() if p.get("changes")]


def export_day(db, folder, out):
    info = json.loads((folder / "summary.json").read_text())
    path = str(folder / "stats.parquet")
    data = db.execute("""
        select product_id, buyers, sales_rank, viewed_sessions, view_to_purchase
        from read_parquet(?) join ids using(product_id)
        where source_version=? and cutoff_utc=?::timestamptz order by product_id
    """, [path, info["version"], info["cutoff_utc"]]).fetchall()
    stats = {str(pid): values for pid, *values in data}
    if not stats or len(stats) != len(data) or info["minimum_exclusive"] != 30:
        raise ValueError(folder)
    return dump(out / (folder.name + ".json.gz"), dict(info=info, stats=stats))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--catalog", required=True, type=Path)
    p.add_argument("--days", required=True, type=Path)
    p.add_argument("source", nargs="+")
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(config={"threads": 2, "memory_limit": "1GB"}) as db:
        db.execute("SET TimeZone='UTC'")
        meta = a.out / "catalog.json.gz"
        if not meta.exists():
            dump(meta, catalog(db, a.catalog, a.source))
        else:
            items = json.loads(gzip.decompress(meta.read_bytes()))
            db.execute("create table ids as select unnest(?::bigint[]) as product_id",
                       [[p["id"] for p in items]])
        hashes = {meta.name: sha256(meta.read_bytes()).hexdigest()}
        for day in sorted(a.days.glob("????-??-??")):
            hashes[day.name + ".json.gz"] = export_day(db, day, a.out)
        (a.out / "manifest.json").write_text(json.dumps(hashes, indent=2))
        print("exported", len(hashes)-1, flush=True)


if __name__ == "__main__":
    main()
