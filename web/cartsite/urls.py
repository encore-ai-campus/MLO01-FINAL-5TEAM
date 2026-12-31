import os
from django.conf import settings
from django.urls import path
from django.views.generic import RedirectView
from django.views.static import serve

from store import accounts, payments, storefront, views
from store.recommendations import recommendations
from store.screen_events import record_behavior
from store.screen_feedback import record_feedback
from store.screen_reflection import coupon, reflection
from store.product_photos import product_photo


urlpatterns = [
    path("store/payment/<uuid:checkout_id>/", payments.window, name="pay-window"),
    path("store/payment/<uuid:checkout_id>/return/", payments.returned, name="pay-return"),
    path("store/payment/<uuid:checkout_id>/finish/", payments.finish, name="pay-finish"),
    path("store/payment/<uuid:checkout_id>/fail/", payments.failed, name="pay-fail"),
    path("store/login/", accounts.login, name="store-login"),
    path("store/logout/", accounts.logout, name="store-logout"),
    path("store/home/", storefront.home, name="store-home"),
    path("store/", storefront.catalog, name="store-catalog"),
    path("store/products/<slug:product_id>/", storefront.detail, name="store-product"),
    path("store/cart/", storefront.cart, name="store-cart"),
    path("store/complete/<uuid:checkout_id>/", storefront.complete, name="store-complete"),
    path("", RedirectView.as_view(pattern_name="store-home", permanent=False)),
    path("api/cart/", views.cart_detail, name="cart-detail"),
    path("api/screen/csrf/", views.csrf_token, name="screen-csrf"),
    path("api/behavior/view/", record_behavior, name="screen-view"),
    path("api/behavior/cart/", record_behavior, {"kind": "cart"}, name="screen-cart"),
    path("api/behavior/purchase/", record_behavior, {"kind": "purchase"}, name="screen-purchase"),
    path("api/feedback/impression/", record_feedback, {"kind": "impression"}, name="screen-impression"),
    path("api/feedback/click/", record_feedback, {"kind": "click"}, name="screen-click"),
    path("api/recommendations/", recommendations, name="recommendations"),
    path("api/screen/reflection/", reflection, name="screen-reflection"),
    path("api/screen/coupon/", coupon, name="screen-coupon"),
    path("api/cart/add/", views.cart_add, name="cart-add"),
    path("api/cart/update/", views.cart_update, name="cart-update"),
    path("api/cart/remove/", views.cart_remove, name="cart-remove"),
    path("api/cart/clear/", views.cart_clear, name="cart-clear"),
    # 로컬에서 실행하는 이 화면의 정적 파일은 static 디렉터리에서만 제공합니다.
    path("product-photos/<int:product_id>.webp", product_photo, name="product-photo"),
    path("static/<path:path>", serve, {"document_root": settings.BASE_DIR / "static"}),
]

if settings.CHAT_ENABLED:
    from store.chat import ask
    if os.getenv("SHOP_PHOTO_SEARCH") == "1":
        from store.photo_search import photo_search, thumbnail

        urlpatterns.append(path("api/chat/photo/", photo_search, name="photo-search"))
        urlpatterns.append(path("api/chat/photo/<int:product_id>/", thumbnail, name="photo-thumb"))

    urlpatterns.append(path("api/chat/", ask, name="store-chat"))
