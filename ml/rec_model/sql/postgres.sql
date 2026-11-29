CREATE SCHEMA IF NOT EXISTS rec;
-- PostgreSQL serving schema. Use parameterized batched reads, not per-item queries.
CREATE TABLE IF NOT EXISTS rec.recommendation_relation_versions (
 retriever_version text PRIMARY KEY,
 state text NOT NULL CHECK (state IN ('loading','ready','failed')),
 source_sha256 text NOT NULL,
 expected_rows bigint NOT NULL,
 train_cutoff_time_utc timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS rec.item_neighbors (
 retriever_version text NOT NULL REFERENCES rec.recommendation_relation_versions,
 source_item_id bigint NOT NULL,
 neighbor_item_id bigint NOT NULL,
 similarity double precision NOT NULL CHECK (similarity >= 0 AND similarity <= 1.000001),
 neighbor_rank smallint NOT NULL CHECK (neighbor_rank BETWEEN 1 AND 100),
 PRIMARY KEY (retriever_version,source_item_id,neighbor_item_id),
 UNIQUE (retriever_version,source_item_id,neighbor_rank),
 CHECK (source_item_id <> neighbor_item_id)
);
