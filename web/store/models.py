import logging
import uuid

from django.conf import settings
from django.contrib.postgres.functions import TransactionNow
from django.db import models, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone


CART_QUANTITY_LIMIT = 99


class UserPrivacy(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE,
                                related_name="privacy")
    is_analytics_consented = models.BooleanField(default=False, db_default=False)
    consented_at = models.DateTimeField(null=True)
    is_test_account = models.BooleanField(default=False, db_default=False)
    deletion_requested_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "user_privacy"


class DeletedUser(models.Model):
    account_id = models.IntegerField(primary_key=True)
    deleted_at = models.DateTimeField(db_default=TransactionNow())

    class Meta:
        db_table = "deleted_user"


@receiver(post_delete, sender=settings.AUTH_USER_MODEL)
def log_account_deletion(sender, instance, using, **kwargs):
    # The database records the ID before DELETE. Log only committed deletions.
    account_id = instance.pk
    transaction.on_commit(
        lambda: logging.getLogger(__name__).info("account_deleted account_id=%s", account_id),
        using=using,
    )


class LoginSession(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE,
                                related_name="login_session")
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = "login_session"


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
