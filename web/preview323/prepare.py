"""Materialize as-of product metadata for the local two-day demonstration."""
import json, os
from pathlib import Path
import duckdb

here = Path(__file__).resolve().parent
out = Path(os.environ["CHAT_ASSETS"]).resolve()
source = out / "product-history.csv"
items = json.loads((out/"catalog.js").read_text(encoding="utf8").split("=",1)[1].strip().rstrip(";"))
db = duckdb.connect(config={"threads": 2})
db.execute("SET TimeZone='UTC'")
db.execute("create table ids(id bigint)")
db.executemany("insert into ids values (?)", [(int(x["id"]),) for x in items])
for day in ("08","09"):
    at = f"2019-11-{day}T12:00:00+00:00"
    stats = out/"week7-data03"/("verified-"+day)/"stats.parquet"
    records = db.execute("""
        with meta as (
          select product_id,brand,price,observed_at,category_code
          from read_csv_auto(?,types={'observed_at':'TIMESTAMPTZ','event_seq':'BIGINT'})
          join ids on product_id=id where observed_at<=?::timestamptz
          qualify row_number() over(partition by product_id order by observed_at desc, source desc,event_seq desc)=1
        )
        select m.*,s.buyers,s.viewed_sessions,s.view_to_purchase,s.cutoff_utc,s.source_version,s.sales_rank
        from meta m left join read_parquet(?) s on m.product_id=s.product_id and s.cutoff_utc::timestamptz<?::timestamptz
        """,[str(source),at,str(stats),at]).fetchall()
    index={str(x[0]):x for x in records}
    rows=[]
    for p in items:
        if p["id"] not in index:
            continue
        pid,brand,price,obs,code,buyers,n,rate,cutoff,version,sales=index[p["id"]]
        p=dict(p,brand=brand or "",price=str(price or 0),observed=obs.isoformat(),code=code,
               buyers=buyers or 0,sales=sales,viewed_sessions=n or 0,view_to_purchase=rate,
               cutoff_utc=str(cutoff),source_version=version)
        rows.append(p)
    print(day,len(rows),sum(bool(x["source_version"]) for x in rows),sum(x["brand"]=="lg" for x in rows))
    (out/("demo"+day+".json")).write_text(json.dumps(dict(at=at,rows=rows),ensure_ascii=False),encoding="utf8")
