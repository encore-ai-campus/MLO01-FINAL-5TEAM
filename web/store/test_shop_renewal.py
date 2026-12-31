from django.template.loader import render_to_string
from django.test import SimpleTestCase


class ShopRenewalTests(SimpleTestCase):
    def test_home_connects_catalog_photos_and_theme(self):
        html = render_to_string("store_home.html", {"is_home": True})
        self.assertIn('id="theme-toggle"', html)
        self.assertIn("shop-photos.js", html)
        self.assertIn("renewal.js", html)
        self.assertIn('class="edit-slide"', html)

    def test_detail_displays_checkout_rate_and_keeps_buy_button(self):
        html = render_to_string("store_detail.html", {
            "product": {"id": 4800013, "price": 115.81, "price_unit": "$"},
            "toss_enabled": True, "default_category_icon": "category-icons/other.svg",
        })
        self.assertIn("162,134원", html)
        self.assertIn('data-buy-product="4800013"', html)
