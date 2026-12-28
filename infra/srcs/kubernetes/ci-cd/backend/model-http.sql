-- Minimal read-side relations for the isolated API. Never executed against a supplied DSN.
CREATE SCHEMA rec;
CREATE TABLE rec.recommendation_relation_version (retriever_version text PRIMARY KEY, state text);
INSERT INTO rec.recommendation_relation_version VALUES ('ci-relation', 'ready');
CREATE TABLE rec.item_neighbor (
    retriever_version text, source_item_id bigint, neighbor_item_id bigint,
    similarity double precision, neighbor_rank integer
);
INSERT INTO rec.item_neighbor
SELECT 'ci-relation', 1, id, (151 - id) / 150.0, id - 1 FROM generate_series(2, 150) AS id;

CREATE SCHEMA catalog;
CREATE TABLE catalog.product_history (
    product_id bigint, category_id bigint, category_code text, brand text, price numeric,
    observed_at timestamptz, source text, event_seq bigint
);
INSERT INTO catalog.product_history
SELECT id, id % 3, 'category-' || (id % 3), 'brand-' || (id % 5), id + 10,
       '2019-11-01 00:00:00+00', 'ci', id FROM generate_series(1, 150) AS id;
