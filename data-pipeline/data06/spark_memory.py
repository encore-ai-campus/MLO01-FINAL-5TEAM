"""Bound driver-side metadata; preserve explicit spark-submit configuration."""
import os

LIMITS = {
    'spark.sql.ui.retainedExecutions': ('DATA06_UI_RETAINED_EXECUTIONS', 20),
    'spark.ui.retainedJobs': ('DATA06_UI_RETAINED_JOBS', 20),
    'spark.ui.retainedStages': ('DATA06_UI_RETAINED_STAGES', 50),
    'spark.ui.retainedTasks': ('DATA06_UI_RETAINED_TASKS', 1000),
    'spark.sql.streaming.ui.retainedProgressUpdates': ('DATA06_UI_RETAINED_PROGRESS', 20),
    'spark.databricks.delta.maxSnapshotLineageLength': ('DATA06_DELTA_SNAPSHOT_LINEAGE', 10),
}


def memory_options(environ=None, explicit=None):
    environ = os.environ if environ is None else environ
    explicit = {} if explicit is None else explicit
    options = {}
    for name, (environment, default) in LIMITS.items():
        if name in explicit:
            continue
        raw = environ.get(environment, str(default))
        try:
            value = int(raw)
        except (ValueError, TypeError):
            raise ValueError(f'{environment} must be a positive integer') from None
        if value < 1:
            raise ValueError(f'{environment} must be a positive integer')
        options[name] = str(value)
    return options
