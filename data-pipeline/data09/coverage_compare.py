"""Exact three-way multiplicity and event-ID comparison, one Delta scan each."""
from contextlib import contextmanager
from pyspark import StorageLevel
from pyspark.sql import functions as F


@contextmanager
def cached_clean(frame):
    # Narrow columns only; do not grow the driver's Java heap with the prefix.
    frame.persist(StorageLevel.DISK_ONLY)
    try:
        yield frame
    finally:
        frame.unpersist(blocking=True)


def exact_rows_match(source, raw, clean):
    """Equal counts for every (partition, offset, event_id), including duplicates.

    A wrong event ID at an existing offset forms a different group and fails.
    This is an exact comparison, not a checksum or min/max-only shortcut.
    """
    keys = ['partition', 'offset', 'event_id']
    zero = F.lit(0)
    inputs = (source.select(*keys).withColumn('_stage', F.lit(0)).withColumn('_invalid', zero)
              .unionByName(raw.select(*keys).withColumn('_stage', F.lit(1)).withColumn('_invalid', zero)))
    invalid = (F.col('clean_partition').isNull() | F.col('clean_offset').isNull()
               | F.col('judge_result').isNull())
    inputs = inputs.unionByName(clean.select(*keys, invalid.cast('int').alias('_invalid'))
                               .withColumn('_stage', F.lit(2)))
    counts = inputs.groupBy(*keys).agg(
        *[F.sum(F.when(F.col('_stage') == n, 1).otherwise(0)).alias(f'c{n}') for n in range(3)],
        F.max('_invalid').alias('invalid'))
    mismatch = ((F.col('c0') != 1) | (F.col('c1') != 1) | (F.col('c2') != 1)
                | (F.col('invalid') != 0))
    result = counts.agg(F.max(mismatch.cast('int')).alias('mismatch')).first()
    return result['mismatch'] in (None, 0)
