"""Preserve completed purchases with the cart commit; leave existing records intact."""
from django.contrib.postgres.functions import TransactionNow
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("store", "0006_public_sample_products")]
    operations = [migrations.CreateModel(
        name="PurchaseReceipt",
        fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("checkout_id", models.UUIDField()),
            ("raw_session_id", models.CharField(max_length=40)),
            ("request_signature", models.CharField(max_length=64)),
            ("receipt", models.JSONField()),
            ("created_at", models.DateTimeField(auto_now_add=True, db_default=TransactionNow())),
            ("cart", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="store.cart")),
        ],
        options={
            "db_table": '\"web\".\"purchase_receipt\"',
            "constraints": [models.UniqueConstraint(fields=("cart", "checkout_id"),
                                                     name="purchase_receipt_checkout_uniq")],
        },
    )]
