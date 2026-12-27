-- A later action on any product can keep the entire session open.
WITH ordered AS (
    SELECT user_id, product_id, event_time, event_type, price, source_file, source_row,
           row_number() OVER w AS pos,
           lag(event_time) OVER w AS prior_at
    FROM raw
    WHERE event_time >= $cutoff - INTERVAL '7 days' AND event_time < $cutoff
      AND user_id % $parts = $part
    WINDOW w AS (PARTITION BY user_id ORDER BY event_time, source_file, source_row)
), assigned AS (
    SELECT *, sum(CASE WHEN prior_at IS NULL OR event_time-prior_at > INTERVAL '30 minutes'
                       THEN 1 ELSE 0 END) OVER (PARTITION BY user_id ORDER BY pos) AS sid
    FROM ordered
), marked AS (
    SELECT *, max(event_time) OVER (PARTITION BY user_id, sid) AS last_at
    FROM assigned
)
SELECT user_id, sid::BIGINT AS sid, product_id,
       count(*) AS events, countif(event_type='view') AS views,
       min(pos) FILTER (event_type='view') AS first_view,
       max(pos) FILTER (event_type='purchase') AS last_buy,
       min((event_time, source_file, source_row, price)) FILTER (price>0) AS price_start,
       max((event_time, source_file, source_row, price)) FILTER (price>0) AS price_end
FROM marked WHERE last_at + INTERVAL '30 minutes' < $cutoff
GROUP BY user_id, sid, product_id
