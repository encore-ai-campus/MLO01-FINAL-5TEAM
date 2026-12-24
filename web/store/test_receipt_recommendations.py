import json
import os
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from .replay_clock import ReplayClock
from .screen_events import SESSION_COOKIE


class ReceiptRecommendationTests(SimpleTestCase):
    def setUp(self):
        self.checkout = uuid4()
        self.browser = str(uuid4())
        self.client.cookies[SESSION_COOKIE] = self.browser
        self.guest = uuid4()
        for name in ("store.storefront.guest_id", "store.recommendations.guest_id", "store.views.guest_id"):
            self.enterContext(patch(name, return_value=self.guest))
        self.at = datetime(2019, 11, 25, tzinfo=timezone.utc)
        self.receipt = {"items": [{"product_id": str(pid), "price": 11, "quantity": 1}
                                  for pid in (1001, 1002)]}
        self.enterContext(patch("store.purchase.load_receipt", return_value=self.receipt))
        self.enterContext(patch("store.storefront.product_display_names", return_value={}))
        self.enterContext(patch("store.storefront.catalog_time", return_value=self.at))
        self.enterContext(patch("store.storefront.catalog_categories", return_value=[]))
        self.enterContext(patch.dict(os.environ, {"REDIS_URL": "redis://fixture"}))
        self.clock = self.enterContext(patch("store.recommendations.read_clock",
            return_value=ReplayClock("replaying", "run-299", self.at)))
        self.redis = self.enterContext(patch("store.screen_reflection.redis_client")).return_value
        self.redis.get.return_value = None
        self.enterContext(patch("store.recommendations._display_cards"))
        self.upstream = self.enterContext(patch("store.recommendations.internal_request"))

    def page(self):
        return self.client.get(f"/store/complete/{self.checkout}/")

    def fetch(self, token, fallback=False):
        self.upstream.return_value = {
            "recommendations": [1002, "1003", 1001], "is_fallback": fallback,
            "items": [{"item_id": str(pid)} for pid in (1002, 1003, 1001)]}
        return self.client.get("/api/recommendations/", HTTP_X_RECOMMENDATION_CONTEXT=token,
                               HTTP_X_ACTION_CHECKPOINT=json.dumps({"pending": True, "last_action_position": None}))

    def test_receipt_has_shelf(self):
        self.assertContains(self.page(), 'id="recommendation-shelf"')

    def test_signed_receipt_excludes_all_purchases_before_redis_update(self):
        token = self.page().context["recommendation_context"]
        result = self.fetch(token)
        self.assertEqual(result.status_code, 200)
        path, _, body = self.upstream.call_args.args
        self.assertEqual(path, "/internal/recommendations/detail")
        self.assertEqual(body["current_product_id"], 1001)
        self.assertCountEqual(body["excluded_ids"], [1001, 1002])
        self.assertEqual(result.json()["recommendations"], ["1003"])
        self.assertEqual(result.json()["items"], [{"item_id": "1003"}])

    def test_receipt_rechecks_purchase_position_before_showing_neighbors(self):
        position = {"run_id": "run-299", "partition": 1, "offset": 42}
        self.redis.get.return_value = json.dumps(position)
        token = self.page().context["recommendation_context"]
        self.upstream.side_effect = [
            {"status": "unavailable", "fallback_reason": "action_not_applied", "items": [], "recommendations": []},
            {"recommendations": [1001, 1003, 1002], "is_fallback": False,
             "items": [{"item_id": str(pid)} for pid in (1001, 1003, 1002)]},
        ]
        self.assertEqual(self.fetch(token).json()["fallback_reason"], "action_not_applied")
        result = self.fetch(token).json()
        self.assertEqual(result["recommendations"], [1003])
        self.assertEqual(result["items"], [{"item_id": "1003"}])
        for call in self.upstream.call_args_list:
            self.assertEqual(call.args[2]["last_purchase_position"], position)
            self.assertCountEqual(call.args[2]["excluded_ids"], [1001, 1002])

    def test_live_fallback_preserves_previous_purchases(self):
        self.clock.return_value = ReplayClock("no_replay", None, self.at)
        with patch("store.recommendations.CartAction.objects.filter") as query:
            query.return_value.values_list.return_value.distinct.return_value = [1040, 1001]
            response = self.fetch(self.page().context["recommendation_context"], fallback=True)
        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(self.upstream.call_args.args[2]["excluded_ids"], [1001, 1002, 1040])
        self.assertEqual(response.json()["recommendations"], ["1003"])

    def test_receipt_context_cannot_be_reused_by_another_browser(self):
        token = self.page().context["recommendation_context"]
        self.assertTrue(token)
        self.client.cookies[SESSION_COOKIE] = str(uuid4())
        self.assertEqual(self.fetch(token).status_code, 403)
        self.upstream.assert_not_called()

    def test_empty_receipt_has_no_shelf(self):
        self.receipt["items"] = []
        self.assertNotContains(self.page(), 'id="recommendation-shelf"')
