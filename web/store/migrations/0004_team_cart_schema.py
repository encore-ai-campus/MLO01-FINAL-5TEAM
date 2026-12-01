"""Install the team cart schema; retain earlier sample carts outside the live tables."""

import uuid

from django.contrib.postgres.functions import TransactionNow
from django.db import migrations, models
from django.utils import timezone


# A canonical positive decimal slug already denotes a shared catalog ID. Other
# samples get stable local-only numbers disjoint from shared IDs and from each other.
SET_PRODUCT_IDS = """
UPDATE public.store_product
   SET catalog_id = CASE
       WHEN id ~ '^[1-9][0-9]{0,18}$'
        AND (length(id) < 19 OR id COLLATE "C" <= '9223372036854775807') THEN id::bigint
       ELSE -(art::bigint + 1)
   END;
"""

# Migrate all rows of a cart together. A line that cannot be represented in the
# new contract, or an action whose delivery state is unknown, keeps the whole
# original cart in the archive, including all replay/deduplication records.
COPY_CARTS = """
WITH ineligible AS (
    SELECT l.cart_id
      FROM public.store_cartline AS l
      JOIN public.store_product AS p ON p.id = l.product_id
     WHERE p.catalog_id < 0 OR l.quantity NOT BETWEEN 1 AND 99
    UNION ALL
    SELECT a.cart_id
      FROM public.store_cartaction AS a
      LEFT JOIN public.store_product AS p ON p.id = a.product_id
     WHERE p.catalog_id < 0
        OR a.status NOT IN ('pending', 'applied') OR a.eligible_at IS NULL
        OR a.action_type NOT IN ('add', 'update', 'remove', 'clear')
        OR (a.action_type = 'clear') <> (a.product_id IS NULL)
        OR (a.action_type = 'add' AND a.target_quantity IS NOT NULL)
        OR (a.action_type = 'update' AND (a.target_quantity IS NULL OR a.target_quantity NOT BETWEEN 0 AND 99))
        OR (a.action_type IN ('remove', 'clear') AND a.target_quantity IS DISTINCT FROM 0)
)
INSERT INTO web.cart (cart_id, revision, updated_at)
SELECT c.id, c.revision, COALESCE((SELECT max(a.created_at) FROM public.store_cartaction a
                                  WHERE a.cart_id = c.id), CURRENT_TIMESTAMP)
  FROM public.store_cart c
 WHERE NOT EXISTS (SELECT 1 FROM ineligible WHERE cart_id = c.id);

INSERT INTO web.cart_line (id, cart_id, product_id, quantity)
SELECT l.id, l.cart_id, p.catalog_id, l.quantity
  FROM public.store_cartline l
  JOIN web.cart c ON c.cart_id = l.cart_id
  JOIN public.store_product p ON p.id = l.product_id;

INSERT INTO web.cart_action (id, cart_id, event_id, action_type, product_id,
                             quantity_delta, target_quantity, created_at,
                             delivery_status, eligible_at, applied_at, confirmed_at)
SELECT a.id, a.cart_id, a.event_id, a.action_type, p.catalog_id,
       a.delta, a.target_quantity, a.created_at, a.status,
       a.eligible_at, a.applied_at, a.confirmed_at
  FROM public.store_cartaction a
  JOIN web.cart c ON c.cart_id = a.cart_id
  LEFT JOIN public.store_product p ON p.id = a.product_id;
"""


def preserve_sequences(apps, schema_editor):
    # 0003 starts IDs at zero. Keep the old high-water mark even when the
    # newest rows were deleted or excluded from the active cart schema.
    with schema_editor.connection.cursor() as cursor:
        for old_table, new_table in (("public.store_cartline", "web.cart_line"),
                                     ("public.store_cartaction", "web.cart_action")):
            cursor.execute("SELECT pg_get_serial_sequence(%s, 'id'), pg_get_serial_sequence(%s, 'id')",
                           [old_table, new_table])
            old_sequence, new_sequence = cursor.fetchone()
            cursor.execute(f"SELECT last_value, is_called FROM {old_sequence}")
            last_value, was_called = cursor.fetchone()
            cursor.execute(f"SELECT max(id) FROM {old_table}")
            max_id = cursor.fetchone()[0]
            if max_id is not None and max_id >= last_value:
                last_value, was_called = max_id, True
            cursor.execute(f"ALTER SEQUENCE {new_sequence} MINVALUE 0 START WITH 0")
            cursor.execute("SELECT setval(%s, %s, %s)", [new_sequence, last_value, was_called])


ARCHIVE_LEGACY = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.store_cart) OR
       EXISTS (SELECT 1 FROM public.store_cartline) OR
       EXISTS (SELECT 1 FROM public.store_cartaction) THEN
        CREATE SCHEMA web_cart_legacy_0003;
        ALTER TABLE public.store_cart SET SCHEMA web_cart_legacy_0003;
        ALTER TABLE public.store_cartline SET SCHEMA web_cart_legacy_0003;
        ALTER TABLE public.store_cartaction SET SCHEMA web_cart_legacy_0003;
    ELSE
        DROP TABLE public.store_cartaction, public.store_cartline, public.store_cart;
    END IF;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [("store", "0003_cart_mutations")]

    operations = [
        migrations.RunSQL("""
            LOCK TABLE public.store_cart, public.store_cartaction, public.store_cartline,
                       public.store_product IN ACCESS EXCLUSIVE MODE;
            CREATE SCHEMA IF NOT EXISTS web;
        """),
        migrations.AddField(
            model_name="product", name="catalog_id", field=models.BigIntegerField(null=True),
        ),
        migrations.RunSQL(SET_PRODUCT_IDS),
        migrations.AlterField(
            model_name="product", name="catalog_id", field=models.BigIntegerField(unique=True),
        ),
        # The old physical tables are still needed by the copy below.
        migrations.SeparateDatabaseAndState(state_operations=[
            migrations.DeleteModel(name="CartAction"),
            migrations.DeleteModel(name="CartLine"),
            migrations.DeleteModel(name="Cart"),
        ]),
        migrations.CreateModel(
            name="Cart",
            fields=[
                ("cart_id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("user_id", models.BigIntegerField(null=True, blank=True)),
                ("revision", models.PositiveBigIntegerField(default=0, db_default=0)),
                ("updated_at", models.DateTimeField(auto_now=True, db_default=TransactionNow())),
            ],
            options={"db_table": '"web"."cart"'},
        ),
        migrations.CreateModel(
            name="CartLine",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("cart", models.ForeignKey(on_delete=models.CASCADE, to="store.cart")),
                ("product_id", models.BigIntegerField()),
                ("quantity", models.IntegerField(default=1, db_default=1)),
            ],
            options={
                "db_table": '"web"."cart_line"',
                "constraints": [
                    models.UniqueConstraint(fields=["cart", "product_id"], name="cart_line_cart_product_uniq"),
                    models.CheckConstraint(condition=models.Q(quantity__range=(1, 99)), name="cart_line_quantity_range"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CartAction",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("cart", models.ForeignKey(on_delete=models.CASCADE, to="store.cart")),
                ("event_id", models.UUIDField()),
                ("action_type", models.TextField()),
                ("product_id", models.BigIntegerField(null=True, blank=True)),
                ("quantity_delta", models.IntegerField()),
                ("target_quantity", models.IntegerField(null=True, blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_default=TransactionNow())),
                ("delivery_status", models.TextField(default="pending", db_default="pending")),
                ("eligible_at", models.DateTimeField(default=timezone.now, db_default=TransactionNow())),
                ("applied_at", models.DateTimeField(null=True, blank=True)),
                ("confirmed_at", models.DateTimeField(null=True, blank=True)),
            ],
            options={
                "db_table": '"web"."cart_action"',
                "indexes": [models.Index(fields=["delivery_status", "eligible_at"], name="cart_action_delivery_ready")],
                "constraints": [
                    models.UniqueConstraint(fields=["cart", "event_id"], name="cart_action_cart_event_uniq"),
                    models.CheckConstraint(
                        condition=(models.Q(action_type="clear", product_id__isnull=True)
                                   | models.Q(action_type__in=["add", "update", "remove"], product_id__isnull=False)),
                        name="cart_action_product_by_type",
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(action_type="add", target_quantity__isnull=True)
                            | (models.Q(target_quantity__isnull=False)
                               & (models.Q(action_type="update", target_quantity__range=(0, 99))
                                  | models.Q(action_type__in=["remove", "clear"], target_quantity=0)))
                        ),
                        name="cart_action_target_by_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(delivery_status__in=["pending", "applied"]), name="cart_action_delivery_state",
                    ),
                ],
            },
        ),
        migrations.RunSQL(COPY_CARTS),
        migrations.RunPython(preserve_sequences),
        migrations.RunSQL(ARCHIVE_LEGACY),
    ]
