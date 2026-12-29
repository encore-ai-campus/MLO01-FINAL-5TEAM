"""Run locally as postgres with Patroni's existing psycopg2. No network DSN."""

import json
import sys
from contextlib import closing

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import encrypt_password


OWNERS = {"team5_shop": "team5_shop", "airflow": "airflow_svc", "mlflow": "mlflow"}
LOGINS = {"rec_api", "rec_writer", "rec_catalog_writer", "rec_pipeline_reader",
          "rec_web", "airflow_svc", "mlflow"}
ROLES = LOGINS | {"team5_shop", "rec_relation_reader", "rec_relation_loader"}
MARK = "team5 cloud_postgresql_apps v1"


def connect(database):
    conn = psycopg2.connect(host="/var/run/postgresql", user="postgres", dbname=database,
                            port=5432, connect_timeout=5,
                            options="-c lock_timeout=3s -c statement_timeout=30s")
    conn.autocommit = True
    return conn


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def member(cur):
    cur.execute("""SELECT system_identifier::text, NOT pg_is_in_recovery(),
                   (SELECT count(*) FROM pg_stat_replication WHERE state='streaming'),
                   current_setting('server_version_num')::int / 10000 FROM pg_control_system()""")
    system, primary, streaming, major = cur.fetchone()
    require(major == 18, "Requires PostgreSQL 18")
    return dict(cluster=system, primary=primary, streaming=streaming)


def inventory(cur):
    cur.execute("""SELECT rolname, rolcanlogin, rolsuper OR rolcreaterole OR rolcreatedb
                   OR rolreplication OR rolbypassrls, shobj_description(oid, 'pg_authid')
                   FROM pg_roles WHERE rolname = ANY(%s)""", (sorted(ROLES),))
    roles = set()
    for name, login, elevated, marker in cur:
        require(marker == MARK and login == (name in LOGINS) and not elevated,
                f"Refusing unmanaged or incompatible role {name}")
        roles.add(name)
    cur.execute("""SELECT datname, pg_get_userbyid(datdba), shobj_description(oid,'pg_database')
                   FROM pg_database WHERE datname = ANY(%s)""", (list(OWNERS),))
    databases = set()
    for name, owner, marker in cur:
        require(marker == MARK and owner == OWNERS[name] and owner in roles,
                f"Refusing unmanaged or incompatible database {name}")
        databases.add(name)
    return roles, databases


def create_roles(cur, missing, passwords):
    require(set(passwords) == LOGINS, "Supply exactly the application login keys")
    with cur.connection:
        for name in sorted(missing):
            role = sql.Identifier(name)
            if name in LOGINS:
                value = passwords[name]
                require(isinstance(value, str) and value.strip() and "\x00" not in value, "Invalid password")
                verifier = encrypt_password(value, name, cur.connection, algorithm="scram-sha-256")
                cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s").format(role), (verifier,))
            else:
                cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
            cur.execute(sql.SQL("COMMENT ON ROLE {} IS %s").format(role), (MARK,))


def create_database(cur, name):
    db = sql.Identifier(name)
    cur.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(db, sql.Identifier(OWNERS[name])))
    with cur.connection:
        cur.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(db))
        if name == "airflow":
            cur.execute("REVOKE TEMPORARY ON DATABASE airflow FROM PUBLIC")
        cur.execute(sql.SQL("COMMENT ON DATABASE {} IS %s").format(db), (MARK,))


def product_sql(source):
    # The upstream psql file owns a transaction. Include its body in the shop transaction.
    lines = [line for line in source.splitlines() if line.strip() and not line.startswith("--")]
    require(lines[:2] == [r"\set ON_ERROR_STOP on", "BEGIN;"] and lines[-1] == "COMMIT;",
            "Review the product search SQL transaction boundaries")
    return "\n".join(lines[2:-1])


def install_shop(cur, ddl):
    cur.execute("SELECT to_regnamespace('rec'), to_regnamespace('catalog'), "
                "to_regnamespace('conversion'), to_regnamespace('web')")
    require(not any(cur.fetchone()), "Refusing an existing shop schema")
    cur.execute("CREATE EXTENSION vector WITH SCHEMA public VERSION '0.8.7'")
    cur.execute("CREATE SCHEMA web AUTHORIZATION rec_web")
    cur.execute("GRANT USAGE, CREATE ON SCHEMA web TO team5_shop")
    cur.execute("GRANT USAGE ON SCHEMA web TO rec_pipeline_reader")
    cur.execute("SET LOCAL ROLE team5_shop")
    for source in ddl:
        cur.execute(source)
    cur.execute("""
        GRANT CONNECT ON DATABASE team5_shop TO rec_api, rec_writer, rec_catalog_writer,
            rec_pipeline_reader, rec_web, rec_relation_reader, rec_relation_loader;
        GRANT TEMPORARY ON DATABASE team5_shop TO rec_writer, rec_catalog_writer, rec_relation_loader;
        GRANT USAGE ON SCHEMA rec TO rec_api, rec_writer, rec_relation_loader, rec_relation_reader;
        GRANT USAGE ON SCHEMA catalog TO rec_api, rec_catalog_writer, rec_relation_reader, rec_web;
        GRANT USAGE ON SCHEMA conversion TO rec_api, rec_pipeline_reader;
        GRANT SELECT ON rec.item_neighbor, rec.recommendation_relation_version TO rec_api, rec_relation_reader;
        GRANT SELECT, INSERT ON rec.item_neighbor, rec.recommendation_relation_version TO rec_writer, rec_relation_loader;
        GRANT SELECT ON catalog.product_history TO rec_api, rec_web, rec_relation_reader;
        GRANT SELECT, INSERT, MAINTAIN ON catalog.product_history TO rec_catalog_writer;
        GRANT SELECT, INSERT, UPDATE ON conversion.prediction TO rec_api;
        GRANT SELECT ON conversion.prediction TO rec_pipeline_reader;
        COMMENT ON SCHEMA rec IS 'team5 cloud_postgresql_apps v1';
    """)


def writer_can_finish(cur):
    # The relation loader locks the version row and records either ready or failed.
    cur.execute("""SELECT bool_and(has_column_privilege(
        'rec_writer', 'rec.recommendation_relation_version', col, 'UPDATE'))
        FROM unnest(ARRAY['state', 'source_sha256', 'expected_rows', 'train_cutoff_at']) AS cols(col)""")
    return cur.fetchone()[0]


def verify_shop(cur):
    require(writer_can_finish(cur), "Missing rec_writer relation status grants")
    cur.execute("""SELECT extversion, vector_dims('[1,2]'::public.vector),
        has_schema_privilege('rec_web','web','CREATE'),
        has_table_privilege('rec_api','rec.item_neighbor','SELECT'),
        has_table_privilege('rec_writer','rec.recommendation_relation_version','INSERT'),
        has_table_privilege('rec_api','conversion.prediction','UPDATE'),
        has_table_privilege('rec_pipeline_reader','conversion.prediction','SELECT'),
        has_table_privilege('rec_catalog_writer','catalog.product_history','INSERT'),
        has_table_privilege('rec_catalog_writer','catalog.product_attribute','INSERT'),
        has_table_privilege('rec_catalog_writer','catalog.name_embedding','INSERT'),
        NOT has_table_privilege('rec_catalog_writer','catalog.name_embedding','UPDATE,DELETE'),
        NOT has_schema_privilege('rec_catalog_writer','catalog','CREATE')
        FROM pg_extension WHERE extname='vector'""")
    row = cur.fetchone()
    require(row and row[:2] == ("0.8.7", 2) and all(row[2:]), "Check vector and shop grants")


def prepare(cur, payload):
    roles, databases = inventory(cur)
    ddl = payload["ddl"]
    require(len(ddl) == 4, "Missing source SQL")
    ddl[-1] = product_sql(ddl[-1])
    create_roles(cur, ROLES - roles, payload["passwords"])
    for name in sorted(OWNERS.keys() - databases):
        create_database(cur, name)
    with closing(connect("team5_shop")) as shop, shop.cursor() as target:
        target.execute("SELECT obj_description(to_regnamespace('rec'), 'pg_namespace')")
        ready = target.fetchone()[0] == MARK
        with shop:
            if not ready:
                install_shop(target, ddl)
            grant_needed = not writer_can_finish(target)
            if grant_needed:
                target.execute("""GRANT UPDATE (state, source_sha256, expected_rows, train_cutoff_at)
                                  ON rec.recommendation_relation_version TO rec_writer""")
            verify_shop(target)
    unchanged = ready and not grant_needed and roles == ROLES and databases == OWNERS.keys()
    return "unchanged" if unchanged else "created"


def main(mode, cluster=None):
    with closing(connect("postgres")) as admin, admin.cursor() as cur:
        state = member(cur)
        if mode == "inspect":
            inventory(cur)
            print(json.dumps(state))
            return
        require(state["cluster"] == cluster, "Cluster identity changed")
        if mode == "verify":
            require(inventory(cur) == (ROLES, OWNERS.keys()), "Missing database or role")
            with closing(connect("team5_shop")) as shop, shop.cursor() as target:
                verify_shop(target)
            return
        require(mode == "apply" and state["primary"] and state["streaming"] == 2, "Primary changed")
        cur.execute("SELECT pg_try_advisory_lock(hashtext('team5.cloud_postgresql_apps'))")
        require(cur.fetchone()[0], "Another bootstrap is active")
        print(prepare(cur, json.load(sys.stdin)))


if __name__ == "__main__":
    main(*sys.argv[1:])
