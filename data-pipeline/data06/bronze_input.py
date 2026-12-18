"""Read a pinned feedback snapshot for retraining without changing the writer."""
from datetime import datetime, timedelta
import re

TABLE = "bronze_feedback"
FIELDS = (
    "replay_run_id log_id log_type request_id source user_id raw_session_id session_id "
    "event_time_utc replay_time_utc position product_id prediction_id rec_model_version "
    "is_fallback feature_revision feature_read_at conversion_model_version purchase_probability"
).split()


def source(plan):
    pin = plan[TABLE]
    uri = pin["uri"]
    pattern = r"s3a://[a-z0-9.-]+/(?:[a-zA-Z0-9_-]+/)*[a-z0-9-]+/bronze_feedback"
    if not isinstance(uri, str) or not re.fullmatch(pattern, uri):
        raise ValueError("Expected a dedicated bronze_feedback Delta table")
    if type(pin["version"]) is not int or pin["version"] < 0:
        raise ValueError("A nonnegative pinned Delta version is required")
    return dict(uri=uri, version=pin["version"])


def validate(plan, base):
    tables = plan["tables"]
    if (plan["base"] != base or tables.get(TABLE) != source(base)
            or {"feedback_logs", "feedback_raw"}.intersection(tables)):
        raise ValueError("Incompatible frozen snapshot; choose a new output directory")


def window(base, run, start, end):
    if (not run or run != base["run_id"]
            or any(x.utcoffset() != timedelta(0) for x in (start, end))
            or not start < end or start != datetime.fromisoformat(base["start"].replace("Z", "+00:00"))
            or end != datetime.fromisoformat(base["cutoff"].replace("Z", "+00:00"))):
        raise ValueError("Expected the selected run and its exact UTC window")


def extract(spark, base, run, start, end):
    """Use [start, end) for event time and a strict upper bound for replay time."""
    window(base, run, start, end)
    pin = source(base)
    from pyspark.sql import functions as F

    return (spark.read.format("delta").option("versionAsOf", pin["version"]).load(pin["uri"])
            .where((F.col("replay_run_id") == run)
                   & (F.col("event_time_utc") >= F.lit(start))
                   & (F.col("event_time_utc") < F.lit(end))
                   & (F.col("replay_time_utc") < F.lit(end)))
            .select(*FIELDS))


def training_inputs(spark, plan):
    """Return request headers and raw prediction inputs for the shared label policy."""
    base = plan["base"]
    validate(plan, base)
    start, end = [datetime.fromisoformat(base[k].replace("Z", "+00:00")) for k in ("start", "cutoff")]
    feedback = extract(spark, base, base["run_id"], start, end)
    from pyspark.sql import functions as F

    impressions = feedback.where("log_type='impression' AND request_id IS NOT NULL")
    headers = impressions.groupBy("request_id").agg(
        F.first("replay_run_id").alias("replay_run_id"),
        F.first("source").alias("source"),
        F.first("user_id").alias("user_id"),
        F.first("raw_session_id").alias("raw_session_id"),
        F.first("session_id").alias("session_id"),
        F.min("replay_time_utc").alias("requested_at"),
        F.first("rec_model_version").alias("rec_model_version"),
        F.first("is_fallback").alias("is_fallback"),
        F.first("feature_revision").alias("feature_revision"),
        F.first("feature_read_at").alias("feature_read_at"),
        F.sort_array(F.collect_list(F.struct(
            "position", "product_id", "log_id", "prediction_id"
        ))).alias("impressions"),
    )
    predictions = feedback.where("log_type='prediction'").select(
        "replay_run_id", "prediction_id", "request_id", "session_id", "user_id", "source",
        F.col("replay_time_utc").alias("predicted_at"),
        F.col("conversion_model_version").alias("model_version"),
        F.col("purchase_probability").alias("prediction_probability"),
    )
    return headers, predictions
