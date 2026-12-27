\set ON_ERROR_STOP on
BEGIN;
SET LOCAL client_encoding = 'UTF8';
CREATE TEMP TABLE input_product (
    product_id bigint PRIMARY KEY CHECK (product_id > 0),
    category_key text NOT NULL CHECK (btrim(category_key) <> '')
) ON COMMIT DROP;
CREATE TEMP TABLE input_attribute (
    product_id bigint NOT NULL,
    attribute text NOT NULL CHECK (btrim(attribute) <> ''),
    value text NOT NULL,
    unit text,
    type text NOT NULL CHECK (type IN ('number','range','enum','bool')),
    value_num numeric,
    value_max numeric,
    PRIMARY KEY (product_id, attribute)
) ON COMMIT DROP;
-- COPY INPUT
ANALYZE input_product;
ANALYZE input_attribute;
CREATE TEMP TABLE expected_attribute ON COMMIT DROP AS
SELECT a.product_id, p.category_key, a.attribute, a.value, coalesce(a.unit,'') AS unit,
       a.type, a.value_num, a.value_max,
       CASE WHEN a.type = 'number' AND a.value_num IS NOT NULL
            THEN 100 * percent_rank() OVER (
                PARTITION BY p.category_key, a.attribute, coalesce(a.unit,''), a.type, a.value_num IS NULL
                ORDER BY a.value_num)
       END AS percentile
FROM input_attribute a JOIN input_product p USING (product_id);
DO $$
BEGIN
    IF (SELECT count(*) FROM input_product) <> 200458
        OR (SELECT count(*) FROM input_attribute) <> 1068824
        OR (SELECT count(*) FROM expected_attribute) <> 1068824
        OR (SELECT count(DISTINCT product_id) FROM expected_attribute) <> 200458 THEN
        RAISE EXCEPTION 'Source counts or product IDs differ from the summary';
    END IF;
END $$;
INSERT INTO catalog.product_attribute
    (product_id, category_key, attribute, value, unit, type, value_num, value_max, percentile)
SELECT * FROM expected_attribute ON CONFLICT (product_id, attribute) DO NOTHING;
DO $$
BEGIN
    IF (SELECT count(*) FROM catalog.product_attribute) <> 1068824 OR EXISTS (
        SELECT 1 FROM expected_attribute e
        LEFT JOIN catalog.product_attribute t USING (product_id, attribute)
        WHERE t.product_id IS NULL OR ROW(t.*) IS DISTINCT FROM ROW(e.*)
    ) THEN
        RAISE EXCEPTION 'Existing snapshot mismatch, rolling back';
    END IF;
END $$;
COMMIT;
