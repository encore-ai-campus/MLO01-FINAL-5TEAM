"""Rebuild web analytics from a pinned silver snapshot and current exclusion view."""
import argparse
import subprocess

from feedback_storage import feedback_table_names

VIEW_SQL = "SELECT DISTINCT event_user_id FROM web.analysis_excluded_users"
ID_PATTERN = r"^web-[1-9][0-9]*$"


def read_exclusions(spark):
    # libpq connection via PGHOST/PGDATABASE/PGUSER and PGPASSFILE.
    result = subprocess.run(
        ["psql", "-XAtw", "-v", "ON_ERROR_STOP=1", "-c", VIEW_SQL],
        capture_output=True, text=True, check=True, timeout=60)
    return spark.createDataFrame([(v,) for v in result.stdout.splitlines()], "event_user_id string")


def eligible_web(rows, excluded):
    from pyspark.sql import functions as F
    if excluded.where(~F.coalesce(F.col("event_user_id").rlike(ID_PATTERN), F.lit(False))).take(1):
        raise ValueError("Invalid account identifier in exclusion snapshot")
    return (rows.where((F.col("source") == "web") & F.col("user_id").rlike(ID_PATTERN))
            .join(excluded.select(F.col("event_user_id").alias("user_id")), "user_id", "left_anti"))


def rebuild(spark, silver, version, output, excluded):
    from pyspark.sql import functions as F
    if type(version) is not int or version < 0:
        raise ValueError("Pin the silver_behavior version")
    if output.rstrip("/").split("/")[-1] != "web_daily_analysis":
        raise ValueError("Only the dedicated web_daily_analysis table can be replaced")
    if silver.rstrip("/").split("/")[-1] not in {"silver_behavior", "silver_behavior_live"}:
        raise ValueError("Expected silver_behavior")
    spark.conf.set("spark.sql.session.timeZone", "UTC")
    rows = spark.read.format("delta").option("versionAsOf", version).load(silver)
    eligible = eligible_web(rows.where(F.col("judge_result") == "passed"), excluded)
    daily = (eligible.groupBy(F.to_date("event_time_utc").alias("day"), "event_type")
             .agg(F.count("*").alias("events"), F.countDistinct("user_id").alias("users"))
             .withColumn("silver_version", F.lit(version).cast("long")))
    # Replace the full derived table: a revoked user's last group may now be empty.
    daily.write.format("delta").mode("overwrite").save(output)


def purge_confirmed_withdrawals(spark, table, approved_ids, excluded):
    """Explicit maintenance operation only. Never derive withdrawals from exclusion alone."""
    import re
    from delta.tables import DeltaTable
    from pyspark.sql import functions as F
    ids = set(approved_ids)
    if not ids or not all(isinstance(i, str) and re.fullmatch(ID_PATTERN, i) for i in ids):
        raise ValueError("A confirmed withdrawal list is required")
    if table.rstrip("/").split("/")[-1] not in {
        "bronze_behavior", "silver_behavior", "bronze_behavior_live", "silver_behavior_live", *feedback_table_names()
    }:
        raise ValueError("Unsupported target")
    if excluded.where(F.col("event_user_id").isin(sorted(ids))).select("event_user_id").distinct().count() != len(ids):
        raise ValueError("Withdrawal is not in the exclusion snapshot")
    condition = (F.col("source") == "web") & F.col("user_id").isin(sorted(ids))
    target = DeltaTable.forPath(spark, table)
    target.delete(condition)
    if spark.read.format("delta").load(table).where(condition).take(1):
        raise RuntimeError("Residual web records after Delta delete")


if __name__ == "__main__":
    from stream import spark_session
    parser = argparse.ArgumentParser()
    parser.add_argument("--silver", required=True)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    session = spark_session("web-daily-analysis")
    try:
        rebuild(session, args.silver, args.version, args.output, read_exclusions(session))
    finally:
        session.stop()
