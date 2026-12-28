"""Menu visibility must agree with a fresh query at the exact screen time."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from django.db import OperationalError, connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

from . import catalog_history as catalog


BASE = datetime(2019, 11, 1, 10, 59, 55, tzinfo=timezone.utc)


def menu(seconds):
    return catalog.catalog_categories(BASE + timedelta(seconds=seconds))


@skipUnless(connection.vendor == "postgresql", "Catalog history requires PostgreSQL")
class CategoryMenuTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(catalog, "CATALOG_CACHE_TTL_S", 5.0))
        self.enterContext(patch.object(catalog, "_COLUMNS_CACHE", {}))
        self.enterContext(patch.object(catalog, "_CATEGORY_CACHE", catalog.OrderedDict(), create=True))
        with connection.cursor() as cursor:
            cursor.execute("CREATE SCHEMA IF NOT EXISTS catalog")
            cursor.execute("""CREATE TABLE catalog.product_history (
                product_id bigint, category_code text, category_id bigint, brand text,
                price double precision, observed_at timestamptz, source text, event_seq bigint
            )""")

    def add(self, product, second, code, price=1):
        with connection.cursor() as cursor:
            cursor.execute("""INSERT INTO catalog.product_history VALUES
                (%s, %s, 19, 'test', %s, %s, 'source', 1)""",
                           [product, code, price, BASE + timedelta(seconds=second)])

    def test_exact_visibility_matches_uncached_during_forward_and_reverse_playback(self):
        self.add(1, 0, "a")
        self.add(2, 1, "a")
        self.add(1, 2, "b")
        self.add(2, 2.5, "a", 0)
        self.add(1, 3, "b", float("inf"))
        self.add(3, 3.5, None)
        self.add(4, 4, "a")
        self.add(3, 4.5, "b", float("nan"))
        self.add(5, 5, "c")
        times = [-1, 0, 1.999999, 2, 2.5, 3, 3.5, 4, 4.5, 4.999999, 5, 2, 0]
        with patch.object(catalog, "CATALOG_CACHE_TTL_S", 0):
            expected = [menu(t) for t in times]
        catalog.history_order_columns()
        with CaptureQueriesContext(connection) as queries:
            actual = [menu(t) for t in times]
        self.assertEqual(actual, expected)
        self.assertLessEqual(len(queries), 2)

    def test_legacy_same_timestamp_uses_last_source_then_sequence(self):
        self.add(1, 0, "a")
        with connection.cursor() as cursor:
            cursor.executemany("""INSERT INTO catalog.product_history VALUES
                (1, %s, 19, 'test', %s, %s, %s, %s)""", [
                ("b", 1, BASE, "z", 1), ("c", 1, BASE, "z", 2), ("d", 1, BASE, "a", 3),
                ("e", 0, BASE + timedelta(seconds=1), "z", 1),
            ])
            cursor.execute("ALTER TABLE catalog.product_history RENAME observed_at TO observed_time_utc")
            cursor.execute("ALTER TABLE catalog.product_history RENAME source TO source_file")
            cursor.execute("ALTER TABLE catalog.product_history RENAME event_seq TO source_row")
        self.assertEqual([key for key, _ in menu(0)], ["c"])
        with self.assertNumQueries(0):
            self.assertEqual(menu(1), [])

    def test_initial_category_lasts_until_its_last_listed_product_disappears(self):
        self.add(1, -3600, "shared")
        self.add(2, -3600, "shared")
        self.add(3, -3600, "shared", 0)
        self.add(1, 0, "other")
        self.add(2, 1, "shared", 0)
        self.add(3, 1, "shared", 0)
        self.add(1, 2, "shared")
        self.assertEqual([key for key, _ in menu(-1)], ["shared"])
        with self.assertNumQueries(0):
            self.assertEqual([key for key, _ in menu(0)], ["other", "shared"])
            self.assertEqual([key for key, _ in menu(1)], ["other"])
            self.assertEqual([key for key, _ in menu(2)], ["shared"])

    def test_empty_result_expires_without_sliding_or_mutation(self):
        with patch.object(catalog.time, "monotonic", return_value=10.0) as clock:
            menu(0).append(("foreign", "foreign"))
            self.add(1, 0, "new")
            clock.return_value = 14.99
            self.assertEqual(menu(0), [])
            clock.return_value = 15.0
            self.assertEqual([key for key, _ in menu(0)], ["new"])

    def test_database_identity_and_cache_bypass(self):
        self.add(1, 0, "one")
        first = menu(1)
        self.add(2, 0, "two")
        with patch.dict(connection.settings_dict, {"NAME": "other"}):
            self.assertEqual(len(menu(1)), 2)
        with patch.object(catalog, "CATALOG_CACHE_TTL_S", 0):
            self.assertEqual(len(menu(1)), 2)
        self.assertEqual(menu(1), first)


class CategoryLoadTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch.object(catalog, "CATALOG_CACHE_TTL_S", 5.0))
        self.enterContext(patch.object(catalog, "_CATEGORY_CACHE", catalog.OrderedDict(), create=True))
        self.enterContext(patch.object(catalog, "history_order_columns", return_value=("t", "s", "n")))
        self.enterContext(patch.object(catalog, "_catalog_database_key", return_value=("fixture",)))
        database = self.enterContext(patch.object(catalog, "connection", MagicMock()))
        self.cursor = database.cursor.return_value.__enter__.return_value
        self.cursor.fetchall.return_value = []

    def test_concurrent_misses_issue_one_history_query(self):
        entered, release = Event(), Event()

        def block(*args):
            entered.set()
            self.assertTrue(release.wait(5))

        self.cursor.execute.side_effect = block
        with ThreadPoolExecutor(max_workers=4) as pool:
            first = pool.submit(menu, 0)
            try:
                self.assertTrue(entered.wait(5))
                others = [pool.submit(menu, n) for n in (1, 2, 3)]
            finally:
                release.set()
            self.assertEqual([job.result() for job in [first, *others]], [[]] * 4)
        self.assertEqual(self.cursor.execute.call_count, 1)

    def test_failed_read_can_retry_and_then_hit(self):
        self.cursor.execute.side_effect = [OperationalError("unavailable"), None]
        with self.assertRaises(OperationalError):
            menu(0)
        self.assertEqual(menu(0), [])
        self.assertEqual(menu(0), [])
        self.assertEqual(self.cursor.execute.call_count, 2)
