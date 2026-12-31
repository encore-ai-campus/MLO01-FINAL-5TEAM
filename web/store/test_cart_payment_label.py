from django.template.loader import render_to_string
from django.test import SimpleTestCase


class CartPaymentLabelTests(SimpleTestCase):
    def test_checkout_button_matches_payment_mode(self):
        for enabled, expected in ((True, "구매하기"), (False, "구매하기 (결제 없음)")):
            with self.subTest(enabled=enabled):
                html = render_to_string("store_cart.html", {"toss_enabled": enabled})
                self.assertIn("data-buy-cart", html)
                label = html.split("data-buy-cart", 1)[1].split(">", 1)[1].split("</button>", 1)[0]
                self.assertEqual(label.strip(), expected)
