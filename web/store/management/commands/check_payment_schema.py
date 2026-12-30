"""Check the payment writer without creating tables or submitting a payment."""
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, router

from store.models import TestPaymentOrder


class Command(BaseCommand):
    help = "Verify migration 0010 and payment schema on the Django write connection"

    def handle(self, *args, **options):
        db = connections[router.db_for_write(TestPaymentOrder)]
        with db.cursor() as cursor:
            cursor.execute("""
                SELECT pg_is_in_recovery(), to_regclass('web.test_payment_order'),
                       EXISTS (SELECT 1 FROM django_migrations
                               WHERE app='store' AND name='0010_test_payment_order')
            """)
            replica, table, applied = cursor.fetchone()
            if replica or not table or not applied:
                raise CommandError("Check writer and store.0010_test_payment_order before enabling checkout")
            cursor.execute("""
                SELECT has_table_privilege('web.test_payment_order','SELECT')
                   AND has_table_privilege('web.test_payment_order','INSERT')
                   AND has_table_privilege('web.test_payment_order','UPDATE')
            """)
            if not cursor.fetchone()[0]:
                raise CommandError("Missing payment order privileges")
            cursor.execute("SELECT * FROM web.test_payment_order LIMIT 0")
            if {field.column for field in TestPaymentOrder._meta.local_fields} - {
                col.name for col in cursor.description
            }:
                raise CommandError("Incomplete payment order columns")
        self.stdout.write("Payment writer schema ready")
