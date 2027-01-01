"""Offline regressions with synthetic October and November source columns."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class HomePoolTests(unittest.TestCase):
    def generate(self, extra=""):
        import duckdb
        from data08.make_home_pool import build

        with TemporaryDirectory() as tmp, duckdb.connect() as db:
            root = Path(tmp)
            db.execute("SET timezone='UTC'")
            db.execute("""CREATE TABLE events(
                product_id BIGINT, event_time TIMESTAMPTZ, source_row BIGINT,
                category_code VARCHAR, category_id BIGINT, brand VARCHAR,
                price DOUBLE, event_type VARCHAR, user_id BIGINT)""")
            db.execute("""INSERT INTO events VALUES
                (1,'2019-10-01',1,'a',1,'b',10,'view',1),
                (1,'2019-11-23',2,'a',1,'b',10,'view',1),
                (2,'2019-11-17',3,NULL,22,'b',11,'purchase',2),
                (2,'2019-11-21',4,NULL,22,'b',12,'purchase',2),
                (2,'2019-11-24',5,NULL,22,'b',99,'purchase',3),
                (3,'2019-11-24',6,'a',1,'b',20,'view',1),
                (4,'2019-11-23',7,'a',1,'b',0,'view',1)""")
            if extra:
                db.execute(extra)
            for month, name in [(10, "Oct"), (11, "Nov")]:
                db.execute(
                    f"COPY (SELECT * FROM events WHERE month(event_time)={month}) "
                    f"TO ? (FORMAT PARQUET)",
                    [str(root / f"2019-{name}.parquet")],
                )
            build(root, "demo", root / "out")
            return json.loads((root / "out/pool.json").read_bytes())

    def test_first_observation_and_latest_price_exclude_future_and_zero(self):
        docs = self.generate()
        self.assertEqual(len(docs), 30)
        self.assertEqual(docs[23]["run"], "demo")
        self.assertEqual(docs[23]["valid_until"], docs[24]["available_at"])
        self.assertEqual([p["product_id"] for p in docs[24]["products"]], [3])
        (row,) = docs[23]["products"]
        self.assertEqual(
            (row["product_id"], row["category"], row["price"], row["buyers_7d"]),
            (2, "22", 12, 1),
        )

    def test_limit_gives_small_category_a_turn_and_breaks_ties_by_id(self):
        docs = self.generate("""INSERT INTO events
            SELECT i,'2019-11-23',i,'popular',1,'b',10,'view',1
            FROM range(100,2101) AS t(i)""")
        ids = [p["product_id"] for p in docs[23]["products"]]
        self.assertEqual(ids, [100, 2, *range(101, 2099)])
