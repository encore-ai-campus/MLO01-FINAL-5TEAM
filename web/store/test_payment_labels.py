from django.template.loader import render_to_string
from django.test import SimpleTestCase


class PaymentLabelTests(SimpleTestCase):
    def test_detail_label_matches_checkout_mode(self):
        for enabled, label in ((False, "바로 구매 (결제 없음)"), (True, "바로 구매")):
            with self.subTest(enabled=enabled):
                html = render_to_string("store_detail.html", {
                    "toss_enabled": enabled, "product": {"id": 1}, "default_category_icon": "test.svg",
                })
                self.assertIn(f">{label}</button>", html)

    def test_receipt_label_matches_checkout_mode(self):
        paid = "테스트 결제가 완료되었습니다. 실제 금액은 출금되지 않습니다."
        unpaid = "결제 없이 진행된 구매입니다."
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                html = render_to_string("store_complete.html", {"toss_enabled": enabled, "receipt": {"items": []}})
                self.assertIn(paid if enabled else unpaid, html)
                self.assertNotIn(unpaid if enabled else paid, html)
