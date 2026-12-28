"""Read one product from the last closed snapshot of a single replay."""
import argparse
from datetime import datetime
import json
from pathlib import Path

import duckdb

if __package__:
    from .behavior import snapshot_for
else:
    from behavior import snapshot_for


def lookup(root, product_id, request_at):
    folder = snapshot_for([p.parent for p in root.glob("*/summary.json")], request_at)
    if folder is None:
        return None
    meta = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    with duckdb.connect(config={"threads": 2}) as db:
        db.execute("SET TimeZone='UTC'")
        args = [str(folder / "stats.parquet"), product_id, meta["version"], meta["cutoff_utc"]]
        # Serialize timestamps in UTC inside DuckDB, including in minimal clients without pytz.
        row = db.execute("""
            SELECT to_json(s) FROM read_parquet(?) AS s WHERE product_id=? AND source_version=?
            AND cutoff_utc=CAST(? AS TIMESTAMPTZ)
        """, args).fetchone()
        if row is None:
            return None
        data = json.loads(row[0])
        data["co_purchases"] = db.execute("""
            SELECT CASE WHEN product_id=? THEN other_id ELSE product_id END AS peer, sessions
            FROM read_parquet(?) WHERE (product_id=? OR other_id=?) AND source_version=?
            AND cutoff_utc=CAST(? AS TIMESTAMPTZ) ORDER BY sessions DESC, peer LIMIT 10
        """, [product_id, str(folder / "pairs.parquet"), product_id, product_id, *args[2:]]).fetchall()
        return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("product_id", type=int)
    parser.add_argument("request_at", type=datetime.fromisoformat)
    a = parser.parse_args()
    print(json.dumps(lookup(a.root, a.product_id, a.request_at), default=str, ensure_ascii=False))
