\set ON_ERROR_STOP on
\ir catalog.sql

\ir load-existing.sql

ANALYZE catalog.product_history;
