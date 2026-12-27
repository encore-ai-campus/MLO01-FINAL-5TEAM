\set ON_ERROR_STOP on
BEGIN READ ONLY;
SELECT count(*) AS attribute_rows, count(DISTINCT product_id) AS products,
       count(DISTINCT category_key) AS categories,
       count(*) - count(DISTINCT (product_id, attribute)) AS duplicates,
       count(percentile) AS ranked, min(percentile), max(percentile)
FROM catalog.product_attribute;
SELECT type, count(*), count(value_num) AS numeric_values, count(percentile) AS ranked
FROM catalog.product_attribute GROUP BY type ORDER BY type;
-- Full independent check using the number of strictly smaller observations.
WITH buckets AS (
    SELECT category_key, attribute, unit, value_num, count(*) AS n,
           min(percentile) AS lo, max(percentile) AS hi, count(percentile) AS filled
    FROM catalog.product_attribute WHERE type='number' AND value_num IS NOT NULL
    GROUP BY category_key, attribute, unit, value_num
), totals AS (
    SELECT *, sum(n) OVER w AS population,
           sum(n) OVER (w ORDER BY value_num) - n AS smaller
    FROM buckets WINDOW w AS (PARTITION BY category_key, attribute, unit)
), checked AS (
    SELECT *, CASE WHEN population=1 THEN 0 ELSE 100.0*smaller/(population-1) END AS expected
    FROM totals
)
SELECT sum(n) AS checked_rows, count(*) AS distinct_buckets,
       coalesce(sum(n) FILTER (WHERE filled<>n OR abs(lo-expected)>1e-9 OR abs(hi-expected)>1e-9),0) AS mismatches
FROM checked;
SELECT product_id, category_key, attribute, unit, value_num, percentile
FROM catalog.product_attribute WHERE percentile > 0 AND percentile < 100 ORDER BY product_id, attribute LIMIT 8;
COMMIT;
