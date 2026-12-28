"""Migrate the original login PR without changing web-<id> or rehashing passwords."""
from django.conf import settings
from django.contrib.postgres.functions import TransactionNow
from django.db import migrations, models


MIGRATE_ACCOUNTS = """
LOCK TABLE web.user_account, web.auth_user IN ACCESS EXCLUSIVE MODE;
INSERT INTO web.auth_user
    (id, username, password, is_active, is_staff, is_superuser, first_name, last_name, email, date_joined)
SELECT id, login_id, password_hash, NOT is_withdrawn, false, false, '', '', '', CURRENT_TIMESTAMP
FROM web.user_account;

-- Never reuse a number issued by the old identity sequence, even if its row is gone.
SELECT setval(pg_get_serial_sequence('web.auth_user', 'id'),
              GREATEST((SELECT max(id) FROM web.auth_user),
                       (SELECT last_value FROM web.user_account_id_seq)))
WHERE (SELECT is_called FROM web.user_account_id_seq) OR EXISTS (SELECT FROM web.auth_user);

-- The old model recorded only booleans. Leave unknown consent timestamps null.
INSERT INTO web.user_privacy (user_id, is_analytics_consented, is_test_account, deletion_requested_at)
SELECT id, is_analysis_consented, is_team_test,
       CASE WHEN is_withdrawn OR is_deletion_requested THEN CURRENT_TIMESTAMP END
FROM web.user_account;

INSERT INTO web.login_session (user_id, token_hash, expires_at)
SELECT id, token_hash, expires_at FROM web.user_account
WHERE NOT is_withdrawn AND NOT is_deletion_requested
  AND token_hash IS NOT NULL AND expires_at > CURRENT_TIMESTAMP;
"""


EXCLUSIONS = """
CREATE FUNCTION web.record_deleted_user() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO web.deleted_user (account_id) VALUES (OLD.id) ON CONFLICT DO NOTHING;
    RETURN OLD;
END $$;

CREATE TRIGGER record_deleted_user BEFORE DELETE ON web.auth_user
FOR EACH ROW EXECUTE FUNCTION web.record_deleted_user();

CREATE VIEW web.analysis_excluded_users AS
SELECT 'web-' || u.id AS event_user_id
FROM web.auth_user u
LEFT JOIN web.user_privacy p ON p.user_id = u.id
WHERE p.user_id IS NULL
   OR p.is_analytics_consented IS NOT TRUE
   OR p.is_test_account
   OR p.deletion_requested_at IS NOT NULL
UNION
SELECT 'web-' || d.account_id FROM web.deleted_user d;

REVOKE ALL ON web.auth_user, web.login_session, web.user_privacy, web.deleted_user,
              web.analysis_excluded_users FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'rec_pipeline_reader') THEN
        REVOKE ALL ON web.auth_user, web.login_session, web.user_privacy, web.deleted_user
            FROM rec_pipeline_reader;
        GRANT USAGE ON SCHEMA web TO rec_pipeline_reader;
        GRANT SELECT ON web.analysis_excluded_users TO rec_pipeline_reader;
    END IF;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("store", "0007_user_account"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.CreateModel(
            name="UserPrivacy",
            fields=[
                ("user", models.OneToOneField(on_delete=models.CASCADE, primary_key=True,
                                               related_name="privacy", serialize=False, to=settings.AUTH_USER_MODEL)),
                ("is_analytics_consented", models.BooleanField(db_default=False, default=False)),
                ("consented_at", models.DateTimeField(null=True)),
                ("is_test_account", models.BooleanField(db_default=False, default=False)),
                ("deletion_requested_at", models.DateTimeField(null=True)),
            ],
            options={"db_table": "user_privacy"},
        ),
        migrations.CreateModel(
            name="DeletedUser",
            fields=[
                ("account_id", models.IntegerField(primary_key=True, serialize=False)),
                ("deleted_at", models.DateTimeField(db_default=TransactionNow())),
            ],
            options={"db_table": "deleted_user"},
        ),
        migrations.CreateModel(
            name="LoginSession",
            fields=[
                ("user", models.OneToOneField(on_delete=models.CASCADE, primary_key=True,
                                               related_name="login_session", serialize=False, to=settings.AUTH_USER_MODEL)),
                ("token_hash", models.CharField(max_length=64, unique=True)),
                ("expires_at", models.DateTimeField()),
            ],
            options={"db_table": "login_session"},
        ),
        migrations.RunSQL(MIGRATE_ACCOUNTS),
        migrations.DeleteModel(name="UserAccount"),
        migrations.RunSQL(EXCLUSIONS),
    ]
