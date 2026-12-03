"""Allow purchase actions in web.cart_action constraints."""

from django.db import migrations, models

from ..models import CART_QUANTITY_LIMIT


class Migration(migrations.Migration):
    dependencies = [("store", "0004_team_cart_schema")]

    operations = [
        migrations.RemoveConstraint(model_name="cartaction", name="cart_action_product_by_type"),
        migrations.RemoveConstraint(model_name="cartaction", name="cart_action_target_by_type"),
        migrations.AddConstraint(
            model_name="cartaction",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(action_type="clear", product_id__isnull=True)
                    | models.Q(action_type__in=["add", "update", "remove", "purchase"], product_id__isnull=False)
                ),
                name="cart_action_product_by_type",
            ),
        ),
        migrations.AddConstraint(
            model_name="cartaction",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(action_type="add", target_quantity__isnull=True)
                    | (
                        models.Q(target_quantity__isnull=False)
                        & (
                            models.Q(action_type="update", target_quantity__range=(0, CART_QUANTITY_LIMIT))
                            | models.Q(action_type__in=["remove", "clear"], target_quantity=0)
                            | models.Q(action_type="purchase", target_quantity__gte=1)
                        )
                    )
                ),
                name="cart_action_target_by_type",
            ),
        ),
    ]
