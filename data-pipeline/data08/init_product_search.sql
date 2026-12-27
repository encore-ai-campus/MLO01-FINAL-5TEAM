\set ON_ERROR_STOP on
-- Run once as catalog owner after the DBA enables vector in the target database.
BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE IF NOT EXISTS catalog.product_attribute (
    product_id bigint NOT NULL CHECK (product_id > 0),
    category_key text NOT NULL,
    attribute text NOT NULL,
    value text NOT NULL,
    unit text NOT NULL,
    type text NOT NULL CHECK (type IN ('number','range','enum','bool')),
    value_num numeric,
    value_max numeric,
    percentile double precision CHECK (percentile BETWEEN 0 AND 100),
    PRIMARY KEY (product_id, attribute),
    CHECK ((type = 'range') = (value_max IS NOT NULL)),
    CHECK (value_max IS NULL OR (value_num IS NOT NULL AND value_max >= value_num)),
    CHECK ((type = 'number' AND value_num IS NOT NULL) = (percentile IS NOT NULL)),
    CHECK (value_num IS NULL OR value_num NOT IN ('NaN','Infinity','-Infinity'))
);
CREATE INDEX IF NOT EXISTS product_attribute_lookup
    ON catalog.product_attribute (category_key, attribute, unit, value_num);
CREATE TABLE IF NOT EXISTS catalog.name_embedding (
 model_version text NOT NULL,
 kind text NOT NULL CHECK (kind IN ('category','brand','value')),
 name_key text COLLATE "C" NOT NULL CHECK(name_key <> ''),
 label text NOT NULL,
 embedding vector NOT NULL CHECK (vector_dims(embedding) IN (384,1024)),
 PRIMARY KEY(model_version,kind,name_key)
);
GRANT SELECT, INSERT ON catalog.product_attribute, catalog.name_embedding TO rec_catalog_writer;
COMMIT;
