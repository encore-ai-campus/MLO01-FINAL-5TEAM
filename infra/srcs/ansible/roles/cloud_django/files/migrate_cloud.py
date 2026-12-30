"""Run inside the selected Django image with the existing frontend connection."""
import os


def check_target(cursor):
    cursor.execute("""
        SELECT current_database()='team5_shop', current_user='rec_web',
               NOT pg_is_in_recovery() AND current_setting('transaction_read_only')='off',
               current_schema()='web' AND has_schema_privilege('web','CREATE'),
               obj_description(to_regnamespace('rec'),'pg_namespace')='team5 cloud_postgresql_apps v1',
               to_regclass('public.django_migrations') IS NULL
    """)
    if not all(cursor.fetchone()):
        raise RuntimeError('Require the managed cloud writer and one Django migration history in web')
    cursor.execute("SELECT pg_try_advisory_lock(hashtext('team5.cloud_django'))")
    if not cursor.fetchone()[0]:
        raise RuntimeError('Another migration is running')


def check_release(migrations, commands):
    if ('store', '0010_test_payment_order') not in migrations or 'check_payment_schema' not in commands:
        raise RuntimeError('Approved frontend must contain the payment migration and writer check')


def main():
    import django

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'cartsite.settings')
    django.setup()
    from django.core.management import call_command, get_commands
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    try:
        with connection.cursor() as cursor:
            check_target(cursor)
        executor = MigrationExecutor(connection)
        check_release(executor.loader.disk_migrations, get_commands())
        applied = executor.loader.applied_migrations
        if any(key[0] == 'store' and key not in executor.loader.disk_migrations for key in applied):
            raise RuntimeError('Database has newer store migrations than this release')
        call_command('showmigrations', 'store')
        call_command('migrate', plan=True, interactive=False)
        call_command('migrate', interactive=False)
        call_command('migrate', check_unapplied=True, interactive=False)
        call_command('check_payment_schema')
    finally:
        connection.close()


if __name__ == '__main__':
    main()
