import unittest


class CapacityTests(unittest.TestCase):
    def test_soft_limit_raised_without_exceeding_hard(self):
        from capacity import target_limit

        self.assertEqual(target_limit(1024, 8192, 12), 4096)
        self.assertEqual(target_limit(1024, 2048, 12), 2048)
        self.assertEqual(target_limit(8192, 8192, 12), 8192)

    def test_refuse_insufficient_descriptor_budget(self):
        from capacity import target_limit

        with self.assertRaises(RuntimeError):
            target_limit(1024, 1024, 12)
        with self.assertRaises(RuntimeError):
            target_limit(1024, 2048, 600)

    def test_three_seconds_of_concurrent_views_and_details(self):
        from capacity import LIMITS, RATES, POOL

        self.assertEqual(RATES["view"], 210)
        self.assertEqual(RATES["detail"], 190)
        for kind in ("view", "detail"):
            self.assertGreaterEqual(LIMITS[kind], 3 * RATES[kind])
        self.assertEqual(POOL["limit"], sum(LIMITS.values()))
        self.assertEqual(POOL["limit_per_host"], POOL["limit"])
        self.assertEqual(POOL["keepalive_timeout"], 3)
