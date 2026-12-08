import uuid

from django.contrib.postgres.functions import TransactionNow
from django.db import models
from django.utils import timezone


CART_QUANTITY_LIMIT = 99


class Product(models.Model):
    id = models.SlugField(primary_key=True)
    catalog_id = models.BigIntegerField(unique=True)
    name = models.CharField(max_length=80)
    category = models.CharField(max_length=40)
    price = models.PositiveIntegerField()
    art = models.PositiveSmallIntegerField(unique=True)
    description = models.CharField(max_length=200)


class Cart(models.Model):
    cart_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user_id = models.BigIntegerField(null=True, blank=True)
    revision = models.PositiveBigIntegerField(default=0, db_default=0)
    updated_at = models.DateTimeField(auto_now=True, db_default=TransactionNow())

    class Meta:
        db_table = '"web"."cart"'


class CartLine(models.Model):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE)
    product_id = models.BigIntegerField()
    quantity = models.IntegerField(default=1, db_default=1)

    class Meta:
        db_table = '"web"."cart_line"'
        constraints = [
            models.UniqueConstraint(fields=["cart", "product_id"], name="cart_line_cart_product_uniq"),
            models.CheckConstraint(
                condition=models.Q(quantity__range=(1, CART_QUANTITY_LIMIT)), name="cart_line_quantity_range",
            ),
        ]


class CartAction(models.Model):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE)
    event_id = models.UUIDField()
    action_type = models.TextField()
    product_id = models.BigIntegerField(null=True, blank=True)
    quantity_delta = models.IntegerField()
    target_quantity = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_default=TransactionNow())
    delivery_status = models.TextField(default="pending", db_default="pending")
    eligible_at = models.DateTimeField(default=timezone.now, db_default=TransactionNow())
    applied_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"web"."cart_action"'
        indexes = [models.Index(fields=["delivery_status", "eligible_at"], name="cart_action_delivery_ready")]
        constraints = [
            models.UniqueConstraint(fields=["cart", "event_id"], name="cart_action_cart_event_uniq"),
            models.CheckConstraint(
                condition=(
                    models.Q(action_type="clear", product_id__isnull=True)
                    | models.Q(action_type__in=["add", "update", "remove", "purchase"], product_id__isnull=False)
                ),
                name="cart_action_product_by_type",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(action_type="add", target_quantity__isnull=True)
                    | (models.Q(target_quantity__isnull=False)
                       & (models.Q(action_type="update", target_quantity__range=(0, CART_QUANTITY_LIMIT))
                          | models.Q(action_type__in=["remove", "clear"], target_quantity=0)
                          | models.Q(action_type="purchase", target_quantity__gte=1)))
                ),
                name="cart_action_target_by_type",
            ),
            models.CheckConstraint(
                condition=models.Q(delivery_status__in=["pending", "applied"]), name="cart_action_delivery_state",
            ),
        ]


class PurchaseReceipt(models.Model):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE)
    checkout_id = models.UUIDField()
    raw_session_id = models.CharField(max_length=40)
    request_signature = models.CharField(max_length=64)
    receipt = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True, db_default=TransactionNow())

    class Meta:
        db_table = '"web"."purchase_receipt"'
        constraints = [models.UniqueConstraint(
            fields=["cart", "checkout_id"], name="purchase_receipt_checkout_uniq",
        )]
