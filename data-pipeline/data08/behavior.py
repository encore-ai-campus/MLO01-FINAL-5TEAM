"""Build one immutable rolling seven-day snapshot from verified replay Parquet."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb


def select_snapshot(versions, request_at):
    """Use one catalog of version paths per run. At equality keep the older snapshot."""
    if request_at.tzinfo is None:
        raise ValueError("timezone required")
    chosen = max((t for t in versions if t < request_at), default=None)
    return versions[chosen] if chosen is not None else None


def snapshot_for(folders, request_at):
    versions = {}
    for folder in folders:
        info = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        cutoff = datetime.fromisoformat(info["cutoff_utc"])
        if cutoff in versions:
            raise ValueError("ambiguous versions for one cutoff")
        versions[cutoff] = folder
    return select_snapshot(versions, request_at)


def publish(db, minimum):
    if type(minimum) is not int or minimum < 0:
        raise ValueError("minimum must be a nonnegative integer")
    db.execute("""
        CREATE OR REPLACE TEMP TABLE stats AS
        SELECT product_id, views, buyers, viewed_sessions, converted_sessions,
               CASE WHEN viewed_sessions > ? THEN converted_sessions / viewed_sessions END AS view_to_purchase,
               price_start[1] AS first_at, price_end[1] AS last_at,
               price_start[4] AS first_price, price_end[4] AS last_price,
               CASE WHEN (price_start[1],price_start[2],price_start[3]) <>
                              (price_end[1],price_end[2],price_end[3])
                    THEN round(price_end[4]-price_start[4], 2) END AS price_change,
               CASE WHEN buyers>0 THEN row_number() OVER (ORDER BY buyers DESC, product_id) END AS sales_rank,
               CASE WHEN views>0 THEN row_number() OVER (ORDER BY views DESC, product_id) END AS view_rank
        FROM totals""", [minimum])


def aggregate(db, cutoff, minimum, parts=1):
    if cutoff.tzinfo is None or parts < 1:
        raise ValueError("timezone and positive partition count required")
    db.execute("SET TimeZone='UTC'")
    statement = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for part in range(parts):
        prefix = "INSERT INTO per_session " if part else "CREATE TEMP TABLE per_session AS "
        db.execute(prefix + statement, {"cutoff": cutoff, "parts": parts, "part": part})
    db.execute("""
        CREATE TEMP TABLE totals AS
        SELECT product_id, sum(views)::BIGINT AS views,
               count(DISTINCT user_id) FILTER (last_buy IS NOT NULL) AS buyers,
               count(first_view) AS viewed_sessions, count(*) FILTER (WHERE last_buy > first_view) AS converted_sessions,
               min(price_start) AS price_start, max(price_end) AS price_end
        FROM per_session GROUP BY product_id;
        CREATE TEMP TABLE bought AS SELECT user_id, sid, product_id FROM per_session WHERE last_buy IS NOT NULL;
        CREATE TEMP TABLE pairs AS
        SELECT a.product_id, b.product_id AS other_id, count(*) AS sessions
        FROM bought a JOIN bought b USING (user_id, sid)
        WHERE a.product_id < b.product_id GROUP BY a.product_id, b.product_id
    """)
    publish(db, minimum)


def build(db, args, dest):
    db.execute("SET TimeZone='UTC'")
    db.execute("""CREATE TEMP TABLE raw AS
        SELECT user_id, product_id, event_time, event_type, price, source_file, source_row
        FROM read_parquet(?) WHERE event_time >= ? - INTERVAL '7 days' AND event_time < ?""",
               [args.source, args.cutoff, args.cutoff])
    n, valid = db.execute("SELECT count(*),count(user_id) FROM raw").fetchone()
    if not n or valid != n:
        raise ValueError("missing data or replay key")
    aggregate(db, args.cutoff, args.minimum, 16)
    used, sessions = db.execute("""SELECT sum(events),count(*) FROM
        (SELECT sum(events) events FROM per_session GROUP BY user_id,sid)""").fetchone()
    info = dict(version=args.version, cutoff_utc=args.cutoff.astimezone(timezone.utc).isoformat(),
                minimum_exclusive=args.minimum, input_rows=n, excluded_rows=n-used,
                closed_sessions=sessions, window_days=7)
    for table in ("stats", "pairs"):
        info[table] = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        db.execute(f"COPY (SELECT ? AS source_version, ? AS cutoff_utc, * FROM {table}) TO ? (FORMAT PARQUET)",
                   [args.version, args.cutoff, str(dest / (table + ".parquet"))])
    info["ratios"] = db.execute("SELECT count(view_to_purchase) FROM stats").fetchone()[0]
    (dest / "summary.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    print(info, flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", nargs="+")
    parser.add_argument("--cutoff", type=datetime.fromisoformat, required=True)
    parser.add_argument("--minimum", type=int, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or not args.version.strip() or args.cutoff.tzinfo is None:
        parser.error("new output path, version and timezone required")
    with TemporaryDirectory(dir=args.output.parent) as tmp:
        dest = Path(tmp) / "snapshot"
        dest.mkdir()
        with duckdb.connect(config={"threads": 3, "memory_limit": "1700MB",
                                    "temp_directory": str(Path(tmp) / "spill")}) as db:
            build(db, args, dest)
        dest.rename(args.output)


if __name__ == "__main__":
    main()
