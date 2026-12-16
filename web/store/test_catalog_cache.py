"""PostgreSQL checks for product-set validity windows, not rounded timestamps."""
from datetime import datetime, timedelta, timezone
import json
from time import perf_counter
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from . import catalog_history


@skipUnless(connection.vendor == "postgresql", "Catalog validity windows require PostgreSQL")
class CatalogIntervalCacheTests(TestCase):
    base = datetime(2019, 11, 1, tzinfo=timezone.utc)
    first = 9902310001
    second = 9902310002
    third = 9902310003

    def setUp(self):
        catalog_history._CARDS_CACHE.clear()
        catalog_history._COLUMNS_CACHE.clear()
        self.addCleanup(catalog_history._CARDS_CACHE.clear)
        self.addCleanup(catalog_history._COLUMNS_CACHE.clear)
        self.now = 1000.0
        ttl = patch.object(catalog_history, "CATALOG_CACHE_TTL_S", 5.0)
        clock = patch.object(catalog_history.time, "monotonic", side_effect=lambda: self.now)
        ttl.start()
        clock.start()
        self.addCleanup(ttl.stop)
        self.addCleanup(clock.stop)
        self.columns = ("observed_at", "source", "event_seq")
        with connection.cursor() as cursor:
            cursor.execute("CREATE SCHEMA IF NOT EXISTS catalog")
            cursor.execute("""CREATE TABLE IF NOT EXISTS catalog.product_history (
                product_id bigint, category_code text, category_id bigint, brand text,
                price double precision, observed_at timestamptz, source text, event_seq bigint
            )""")

    def insert(self, pid, seconds, price, *, brand="fixture", sequence=1):
        at_column, source_column, sequence_column = self.columns
        with connection.cursor() as cursor:
            cursor.execute(f"""INSERT INTO catalog.product_history
                (product_id, category_code, category_id, brand, price,
                 {at_column}, {source_column}, {sequence_column})
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, [pid, "apparel.shoes", 1, brand, price,
                  self.base + timedelta(seconds=seconds), "cache-fixture", sequence])

    def warm_columns(self):
        self.assertEqual(catalog_history.history_order_columns(), self.columns)

    @staticmethod
    def history_reads(captured):
        return sum("FROM catalog.product_history" in query["sql"]
                   for query in captured.captured_queries)

    def cards(self, seconds, ids=None):
        return catalog_history.cards_for_product_ids(
            self.base + timedelta(seconds=seconds), ids or [self.first]
        )

    def test_thousand_distinct_microseconds_use_one_database_snapshot(self):
        self.insert(self.first, 0, 10)
        self.insert(self.first, 2, 90, sequence=2)
        self.warm_columns()
        started = perf_counter()
        with CaptureQueriesContext(connection) as queries:
            for microsecond in range(1000):
                cards = catalog_history.cards_for_product_ids(
                    self.base + timedelta(microseconds=100000 + microsecond), [self.first]
                )
                self.assertEqual(cards[str(self.first)]["price"], 10)
                if microsecond == 0:
                    first_read_queries = len(queries)
        elapsed = perf_counter() - started
        # The first miss also reads optional presentation names under a savepoint.
        # All later instants in the validity interval must remain query-free.
        self.assertEqual(len(queries), first_read_queries)
        self.assertEqual(self.history_reads(queries), 1)
        print("CATALOG_CACHE_PROBE " + json.dumps({
            "requests": 1000, "distinct_instants": 1000,
            "database_queries": len(queries), "cache_hits": 999,
            "elapsed_seconds": round(elapsed, 6), "price": 10,
        }, sort_keys=True))

    def test_same_five_second_window_keeps_both_prices(self):
        self.insert(self.first, 0, 10)
        self.insert(self.first, 2, 90, sequence=2)
        self.warm_columns()
        with CaptureQueriesContext(connection) as queries:
            before = self.cards(1)
            after = self.cards(3)
        self.assertEqual(before[str(self.first)]["price"], 10)
        self.assertEqual(after[str(self.first)]["price"], 90)
        self.assertEqual(self.history_reads(queries), 2)

    def test_change_boundary_is_exclusive_and_new_start_is_inclusive(self):
        self.insert(self.first, 0, 10)
        self.insert(self.first, 2, 90, sequence=2)
        self.warm_columns()
        with CaptureQueriesContext(connection) as queries:
            prices = [self.cards(t)[str(self.first)]["price"]
                      for t in (1.999999, 2, 2.000001)]
        self.assertEqual(prices, [10, 90, 90])
        self.assertEqual(self.history_reads(queries), 2)

    def test_reverse_time_reloads_only_when_leaving_the_interval(self):
        self.insert(self.first, 0, 10)
        self.insert(self.first, 2, 90, sequence=2)
        self.warm_columns()
        with CaptureQueriesContext(connection) as queries:
            prices = [self.cards(t)[str(self.first)]["price"] for t in (3, 1, 0.5)]
        self.assertEqual(prices, [90, 10, 10])
        self.assertEqual(self.history_reads(queries), 2)

    def test_product_set_uses_latest_start_and_earliest_next_change(self):
        self.insert(self.first, 0, 10)
        self.insert(self.first, 4, 40, sequence=2)
        self.insert(self.second, 1, 7)
        self.insert(self.second, 2, 8, sequence=2)
        self.warm_columns()
        ids = [self.first, self.second]
        with CaptureQueriesContext(connection) as queries:
            current = self.cards(1.5, ids)
            older = self.cards(0.5, ids)
            current_again = self.cards(1.9, ids)
            changed = self.cards(2, ids)
        self.assertEqual(current[str(self.second)]["price"], 7)
        self.assertNotIn(str(self.second), older)
        self.assertEqual(current_again[str(self.second)]["price"], 7)
        self.assertEqual(changed[str(self.second)]["price"], 8)
        self.assertEqual(changed[str(self.first)]["price"], 10)
        self.assertEqual(self.history_reads(queries), 4)

    def test_missing_product_first_arrival_bounds_an_existing_set(self):
        self.insert(self.first, 0, 10)
        self.insert(self.second, 2, 50)
        self.warm_columns()
        ids = [self.first, self.second]
        with CaptureQueriesContext(connection) as queries:
            before = self.cards(1, ids)
            repeated = self.cards(1.5, ids)
            after = self.cards(2, ids)
        self.assertNotIn(str(self.second), before)
        self.assertNotIn(str(self.second), repeated)
        self.assertEqual(after[str(self.second)]["price"], 50)
        self.assertEqual(self.history_reads(queries), 2)

    def test_all_missing_cards_still_expire_at_the_first_arrival(self):
        self.insert(self.first, 2, 50)
        self.warm_columns()
        with CaptureQueriesContext(connection) as queries:
            before = self.cards(1)
            repeated = self.cards(1.5)
            after = self.cards(2)
        self.assertEqual(before, {})
        self.assertEqual(repeated, {})
        self.assertEqual(after[str(self.first)]["price"], 50)
        self.assertEqual(self.history_reads(queries), 2)

    def test_ttl_expiry_reloads_and_hits_do_not_extend_it(self):
        self.insert(self.first, 0, 10)
        self.warm_columns()
        with CaptureQueriesContext(connection) as queries:
            self.cards(1)
            self.now = 1004.999
            self.cards(1.1)
            self.now = 1005.0
            self.cards(1.2)
        self.assertEqual(self.history_reads(queries), 2)

    def test_slow_snapshot_read_is_included_in_the_ttl(self):
        self.insert(self.first, 0, 10)
        self.warm_columns()

        def delay_snapshot(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if "WITH snapshot AS MATERIALIZED" in sql:
                self.now += 3
            return result

        with connection.execute_wrapper(delay_snapshot):
            self.cards(1)
        self.assertEqual(self.now, 1003)
        self.now = 1005
        with CaptureQueriesContext(connection) as queries:
            self.cards(1.1)
        self.assertEqual(self.history_reads(queries), 1)

    def test_newly_inserted_history_waits_for_original_ttl(self):
        self.warm_columns()
        self.assertEqual(self.cards(1), {})
        self.insert(self.first, 2, 50)
        self.now = 1004.999
        self.assertEqual(self.cards(3), {})
        self.now = 1005.0
        self.assertEqual(self.cards(3)[str(self.first)]["price"], 50)

    def test_card_copies_and_product_order_do_not_leak_mutations(self):
        self.insert(self.first, 0, 10)
        self.insert(self.second, 0, 20)
        self.warm_columns()
        with CaptureQueriesContext(connection) as queries:
            first = self.cards(1, [self.first, self.second])
            first[str(self.first)]["price"] = 999
            first["foreign"] = {"price": 1}
            second = self.cards(1.1, [self.second, self.first])
        self.assertEqual(second[str(self.first)]["price"], 10)
        self.assertNotIn("foreign", second)
        self.assertEqual(self.history_reads(queries), 1)

    def test_lru_remains_bounded_and_touches_hits(self):
        for pid in (self.first, self.second, self.third):
            self.insert(pid, 0, 10)
        self.warm_columns()
        with patch.object(catalog_history, "_CATALOG_CACHE_MAX", 2):
            with CaptureQueriesContext(connection) as queries:
                self.cards(1, [self.first])
                self.cards(1, [self.second])
                self.cards(1.1, [self.first])
                self.cards(1, [self.third])
                self.assertEqual(len(catalog_history._CARDS_CACHE), 2)
                self.cards(1, [self.second])
        self.assertEqual(self.history_reads(queries), 4)

    def test_database_identity_partitions_cache_even_with_same_alias(self):
        self.insert(self.first, 0, 10)
        self.warm_columns()
        with CaptureQueriesContext(connection) as queries:
            self.cards(1)
            # Simulate a retargeted connection identity; SQL still uses this
            # isolated test transaction, so this is a namespace-boundary check.
            with patch.dict(connection.settings_dict, {"NAME": "other_catalog_identity"}):
                self.cards(1.1)
            self.cards(1.2)
        self.assertEqual(self.history_reads(queries), 2)

    def test_legacy_history_columns_keep_tie_order_and_interval_bounds(self):
        with connection.cursor() as cursor:
            for old, new in zip(self.columns, ("observed_time_utc", "source_file", "source_row")):
                cursor.execute(f"ALTER TABLE catalog.product_history RENAME COLUMN {old} TO {new}")
        self.columns = ("observed_time_utc", "source_file", "source_row")
        self.insert(self.first, 0, 10, sequence=1)
        self.insert(self.first, 0, 12, sequence=2)
        self.insert(self.first, 2, 90, sequence=3)
        self.warm_columns()
        with CaptureQueriesContext(connection) as queries:
            prices = [self.cards(t)[str(self.first)]["price"] for t in (1, 1.1, 2)]
        self.assertEqual(prices, [12, 12, 90])
        self.assertEqual(self.history_reads(queries), 2)

    def test_disabled_cache_queries_every_time(self):
        self.insert(self.first, 0, 10)
        with patch.object(catalog_history, "CATALOG_CACHE_TTL_S", 0):
            with CaptureQueriesContext(connection) as queries:
                for instant in (1, 1.1, 1.2):
                    self.assertEqual(self.cards(instant)[str(self.first)]["price"], 10)
        self.assertEqual(self.history_reads(queries), 3)
        self.assertEqual(len(catalog_history._CARDS_CACHE), 0)

    def test_zero_and_null_source_prices_keep_their_display_contract(self):
        self.insert(self.first, 0, 0)
        self.insert(self.second, 0, None)
        self.warm_columns()
        with CaptureQueriesContext(connection) as queries:
            self.cards(1, [self.first, self.second])
            cards = self.cards(1.1, [self.first, self.second])
        self.assertIsNone(cards[str(self.first)]["price"])
        self.assertEqual(cards[str(self.first)]["source_price"], 0)
        self.assertIsNone(cards[str(self.second)]["price"])
        self.assertIsNone(cards[str(self.second)]["source_price"])
        self.assertEqual(self.history_reads(queries), 1)
