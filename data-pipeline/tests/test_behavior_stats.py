import unittest
from datetime import datetime, timezone
from importlib.util import find_spec


@unittest.skipUnless(find_spec("duckdb"), "duckdb required")
class BehaviorTest(unittest.TestCase):
    def test_lookup_strict_cutoff_and_reverse_pair(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from data08.read_behavior import lookup

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for day in (8, 9):
                folder = root / str(day)
                folder.mkdir()
                cutoff = datetime(2019, 11, day, 1, tzinfo=timezone.utc)
                meta = {"version": str(day), "cutoff_utc": cutoff.isoformat()}
                (folder / "summary.json").write_text(json.dumps(meta), encoding="utf-8")
                for table in ("stats", "pairs"):
                    self.c.execute(
                        f"COPY (SELECT ? AS source_version, ? AS cutoff_utc, * FROM {table}) "
                        "TO ? (FORMAT PARQUET)", [str(day), cutoff, str(folder / (table + ".parquet"))])
            self.assertIsNone(lookup(root, 2, cutoff.replace(day=8)))
            result = lookup(root, 2, cutoff)
            self.assertEqual(result["source_version"], "8")
            self.assertEqual(result["co_purchases"], [(1, 1)])
            self.assertEqual(lookup(root, 2, cutoff.replace(second=1))["source_version"], "9")
            self.assertIsNone(lookup(root, 999, cutoff))

    def setUp(self):
        import duckdb
        from data08.behavior import aggregate

        self.c = duckdb.connect()
        self.addCleanup(self.c.close)
        self.c.execute("""create table raw(user_id bigint, product_id bigint, event_time timestamptz,
                         event_type varchar, price double, source_file varchar, source_row bigint)""")
        rows = [(1, 1, 0, 'purchase', 50), (1, 1, 0, 'view', 55),
                (2, 1, 1, 'view', 60), (2, 1, 1, 'purchase', 65),
                (2, 2, 2, 'purchase', 80), (2, 2, 3, 'purchase', 80),
                (3, 1, 5, 'view', 75), (3, 1, 35, 'cart', 90),
                (4, 1, 30, 'view', 99), (5, 1, 60, 'view', 999),
                (6, 1, 11, 'view', 0), (6, 1, 12, 'view', 0)]
        for i, (u, p, minute, kind, price) in enumerate(rows):
            self.c.execute("""insert into raw values (?, ?, timestamptz '2019-11-08 00:00:00+00'
                        + ? * interval '1 minute', ?, ?, 'a', ?)""", [u, p, minute, kind, price, i])
        aggregate(self.c, datetime(2019, 11, 8, 1, tzinfo=timezone.utc), 2)

    def test_threshold_and_later_purchase(self):
        self.assertEqual(self.c.execute("select viewed_sessions, converted_sessions, view_to_purchase from stats where product_id=1").fetchone(), (3, 1, 1/3))

    def test_unclosed_and_cutoff_excluded(self):
        self.assertEqual(self.c.execute("select views, buyers, first_price, last_price from stats where product_id=1").fetchone(), (4, 2, 50, 65))

    def test_pair_once(self):
        self.assertEqual(self.c.execute("select product_id, other_id, sessions from pairs").fetchall(), [(1, 2, 1)])

    def test_unique_buyer_tie_order(self):
        self.assertEqual(self.c.execute("select product_id,buyers,sales_rank,view_rank from stats order by product_id").fetchall(), [(1,2,1,1),(2,1,2,None)])

    def test_equal_minimum_suppressed(self):
        from data08.behavior import publish

        publish(self.c, 3)
        self.assertIsNone(self.c.execute("select view_to_purchase from stats where product_id=1").fetchone()[0])



class SnapshotTest(unittest.TestCase):
    @unittest.skipUnless(find_spec("duckdb"), "duckdb required")
    def test_strictly_before_and_rewind(self):
        from data08.behavior import select_snapshot

        earlier = datetime(2019, 11, 8, tzinfo=timezone.utc)
        later = datetime(2019, 11, 9, tzinfo=timezone.utc)
        versions = {earlier: "first", later: "second"}
        self.assertEqual(select_snapshot(versions, later.replace(second=1)), "second")
        self.assertEqual(select_snapshot(versions, later), "first")
        self.assertIsNone(select_snapshot(versions, earlier))


@unittest.skipUnless(find_spec("duckdb"), "duckdb required")
class ZeroConversionTest(unittest.TestCase):
    def test_viewed_without_purchase_is_zero(self):
        import duckdb
        from data08.behavior import aggregate

        with duckdb.connect() as db:
            db.execute("""create table raw as select i as user_id, 1 as product_id,
                timestamptz '2019-11-07 21:00:00+00' as event_time, 'view' as event_type,
                1 as price, 'file' as source_file, i as source_row from range(31) t(i)""")
            aggregate(db, datetime(2019, 11, 8, tzinfo=timezone.utc), 30)
            row = db.execute("select converted_sessions,view_to_purchase from stats").fetchone()
            self.assertEqual(row, (0, 0.0))
