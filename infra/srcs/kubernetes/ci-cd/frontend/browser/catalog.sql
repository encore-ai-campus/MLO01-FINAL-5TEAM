CREATE SCHEMA catalog;
CREATE TABLE catalog.product_history (
    product_id bigint NOT NULL,
    observed_at timestamptz NOT NULL,
    source text NOT NULL,
    event_seq bigint NOT NULL,
    category_code text,
    category_id bigint,
    brand text,
    price numeric
);

INSERT INTO catalog.product_history
    (product_id, observed_at, source, event_seq, category_code, category_id, brand, price)
VALUES
    (900101, '2019-11-03 11:00:00+00', 'storefront-ci.csv', 1, 'electronics.smartphone', 1, 'catalog-ci', 1200),
    (900102, '2019-11-03 11:00:00+00', 'storefront-ci.csv', 2, 'furniture', 2, 'catalog-ci', 1800);
