"""A deployment cannot enable model interpretation via an end-user request."""
import unittest


class ReasonRouting(unittest.TestCase):
    def test_service_never_interprets_with_model(self):
        from reason_route import route
        self.assertEqual(route(None, True), (False, True))
        self.assertEqual(route(None, False), (False, False))

    def test_evaluation_routes(self):
        from reason_route import route
        self.assertEqual(route("rule", True), (False, False))
        for method in ("base", "lora"):
            self.assertEqual(route(method, True), (True, True))
            with self.assertRaises(ValueError):
                route(method, False)
        with self.assertRaises(ValueError):
            route("other", True)
