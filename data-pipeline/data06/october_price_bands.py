"""Derive fixed category quintile boundaries from the last October listing per product."""
import argparse
import json
from pathlib import Path

from pyspark.sql import functions as F

import event_schema as fields
from stream import spark_session


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--october', required=True)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    spark = spark_session('october-price-bands')
    try:
        listings = (spark.read.parquet(args.october)
                    .where((F.col(fields.EVENT_TIME) >= '2019-10-01T00:00:00Z')
                           & (F.col(fields.EVENT_TIME) < '2019-11-01T00:00:00Z')
                           & F.col(fields.PRODUCT_ID).isNotNull())
                    .groupBy(fields.PRODUCT_ID).agg(F.max(F.struct(
                        fields.EVENT_TIME, fields.SOURCE_FILE, fields.SOURCE_ROW,
                        fields.CATEGORY_ID, fields.PRICE)).alias('observed'))
                    .select(f'observed.{fields.CATEGORY_ID}', f'observed.{fields.PRICE}')
                    .where(F.col(fields.CATEGORY_ID).isNotNull()
                           & ~F.isnan(fields.PRICE) & (F.col(fields.PRICE) > 0)))
        bands = (listings.groupBy(fields.CATEGORY_ID)
                 .agg(F.percentile_approx(fields.PRICE, [0.2, 0.4, 0.6, 0.8], 10_000).alias('edges')))
        boundaries = {str(row[fields.CATEGORY_ID]): row.edges for row in bands.collect()}
        with args.output.open('x', encoding='utf-8') as stream:
            json.dump(boundaries, stream, indent=2, sort_keys=True, allow_nan=False)
        print(f'OCTOBER_PRICE_BANDS categories={len(boundaries)}', flush=True)
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
