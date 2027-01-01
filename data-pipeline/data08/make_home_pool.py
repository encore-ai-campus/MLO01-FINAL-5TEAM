"""Daily UTC first-observed demo pools. No customer data in outputs."""

import argparse
import csv
import datetime as dt
import hashlib
import json
from pathlib import Path

import duckdb


def build(src, run, out):
    with duckdb.connect() as c:
        return _generate(c, src, run, out)


def _generate(c, src, run, out):
    if not run.strip():
        raise ValueError("Explicit run required")
    c.execute("set threads=4;set memory_limit='1600MB';set timezone='UTC'")
    files = [str(src / f"2019-{m}.parquet") for m in ("Oct", "Nov")]
    c.from_parquet(files).create_view("events")
    # All observations before first_ts have been searched in both sources.
    # Later records cannot change an earlier minimum or enter a prior window.
    c.execute("""create table seen as select product_id,min(event_time) first_seen
        from events where product_id>0 group by product_id""")
    c.execute("""create table recent as
        select e.product_id, floor(epoch(first_seen))::bigint first_ts,
          floor(epoch(event_time))::bigint ts, event_time, source_row,
          coalesce(nullif(trim(category_code),''),cast(category_id as varchar)) category,
          coalesce(trim(brand),'') brand, price,
          case when event_type='purchase' then user_id end buyer
        from events e join seen using(product_id)
        where first_seen>='2019-10-25' and event_time<first_seen+interval 7 day
        and event_time<'2019-12-01'""")
    docs, audit = [], []
    for day in range(1, 31):
        t = dt.datetime(2019, 11, day, tzinfo=dt.UTC)
        at = int(t.timestamp())
        rows = c.execute(
            """with candidates as (
            select product_id, first_ts, max(ts) as observed,
            first(category order by event_time desc, source_row desc) as cat,
            first(brand order by event_time desc, source_row desc) as label,
            first(price order by event_time desc, source_row desc) as cost,
            count(distinct buyer) as buyers
            from recent where first_ts>=? and ts<? group by product_id,first_ts
        ), eligible as (
            select *,row_number() over (partition by cat order by first_ts desc,product_id) as pos
            from candidates where cost>0 and isfinite(cost)
            and cat is not null and lower(cat) not in ('','unknown','other')
        ) select *,count(*) over () as valid from eligible
        order by pos, first_ts desc, product_id limit 2000""",
            [at - 604800, at],
        ).fetchall()
        total = c.execute(
            "select count(*) from seen where first_seen>=to_timestamp(?) and first_seen<to_timestamp(?)",
            [at - 604800, at],
        ).fetchone()[0]
        products = [
            {
                "product_id": p,
                "listed_at": f,
                "published_at": f,
                "observed_at": o,
                "active": True,
                "category": k,
                "brand": b,
                "price": v,
                "as_of": o,
                "buyers_7d": n,
            }
            for p, f, o, k, b, v, n, _, _ in rows
        ]
        if len({x["product_id"] for x in products}) != len(products):
            raise ValueError("Duplicate product")
        if not all(
            at - 604800 <= p["listed_at"] <= p["observed_at"] < at for p in products
        ):
            raise ValueError("Product outside observation window")
        docs.append(
            {
                "run": run,
                "available_at": at,
                "valid_until": at + 86400,
                "basis": "first_log_observation_demo_only",
                "products": products,
            }
        )
        audit.append(
            [
                t.date().isoformat(),
                total,
                rows[0][-1] if rows else 0,
                len(products),
                len({p["category"] for p in products}),
                sum(p["buyers_7d"] > 0 for p in products),
            ]
        )
    raw = json.dumps(docs, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > 16 * 1024**2:
        raise ValueError("API file limit exceeded")
    out.mkdir(parents=True, exist_ok=False)
    (out / "pool.json").write_bytes(raw)
    with (out / "counts.csv").open("w", newline="", encoding="utf-8") as fp:
        csv.writer(fp).writerows(
            [
                [
                    "date_utc",
                    "first_seen_7d",
                    "valid",
                    "selected",
                    "categories",
                    "with_buyers",
                ],
                *audit,
            ]
        )
    return hashlib.sha256(raw).hexdigest()


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("source", type=Path)
    a.add_argument("run")
    a.add_argument(
        "output", type=Path, help="New directory for pool.json and counts.csv"
    )
    args = a.parse_args()
    print(build(args.source, args.run, args.output))
