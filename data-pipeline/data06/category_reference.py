"""Build pre-December category references; keep raw catalog/history unchanged."""
from pyspark.sql import Window, functions as F
from event_schema import legacy_event_columns


def build_category_reference(frame):
    frame = legacy_event_columns(frame)
    ordered = Window.partitionBy('product_id').orderBy(F.desc('event_time'), F.desc('source'), F.desc('event_seq'))
    return (frame.where((F.col('event_time') >= F.lit('2019-10-01').cast('timestamp')) &
                        (F.col('event_time') < F.lit('2019-12-01').cast('timestamp')))
            .withColumn('_category_last', F.row_number().over(ordered)).where('_category_last = 1')
            .select(F.col('product_id').cast('string').alias('product_id'),
                    F.col('category_id').cast('string').alias('category_id'), 'category_code',
                    F.col('event_time').alias('reference_time_utc'),
                    F.col('source').alias('reference_source_file'), F.col('event_seq').alias('reference_source_row')))


def correct_december_categories(frame, reference):
    frame = legacy_event_columns(frame).withColumn('product_id', F.col('product_id').cast('string'))
    pinned = reference.select('product_id', F.col('category_id').alias('_pinned_category_id'),
        F.col('category_code').alias('_pinned_category_code'), F.lit(True).alias('_category_known'))
    december = (F.col('event_time') >= F.lit('2019-12-01').cast('timestamp')) & (
                 F.col('event_time') < F.lit('2020-01-01').cast('timestamp'))
    return (frame.join(pinned, 'product_id', 'left')
        .withColumn('category_id', F.when(december, F.col('_pinned_category_id')).otherwise(F.col('category_id').cast('string')))
        .withColumn('category_code', F.when(december, F.col('_pinned_category_code')).otherwise(F.col('category_code')))
        .withColumn('category_reference_applied', december)
        .withColumn('category_reference_known', F.when(december, F.coalesce(F.col('_category_known'), F.lit(False))))
        .drop('_pinned_category_id', '_pinned_category_code', '_category_known'))


def reference_mapping(reference):
    return {row.product_id: {'category_id': row.category_id, 'category_code': row.category_code}
            for row in reference.toLocalIterator()}
