"""구매 전환 예측 기록에서 모의 사용자를 만든다.

사용법: python prepare_visits.py <확정 예측 parquet> <출력 csv>
세션마다 예측 한 건을 골라 그때 모델이 기록한 구매 확률과 보던 상품의 가격만 남긴다. 고를 때는 예측 ID의 해시를 쓰므로 다시 돌려도 같다.
"""
import sys

import duckdb

# 원본에 구매 기록이 빈 시간이 있는 날에 시작한 세션은 분석 문서와 같게 뺀다.
QUERY = """
COPY (
  SELECT prob AS probability, price FROM (
    SELECT *, min(ts) OVER (PARTITION BY visit_id) AS started FROM read_parquet('{source}'))
  WHERE price > 0 AND NOT (started >= TIMESTAMP '2019-11-14' AND started < TIMESTAMP '2019-11-18')
  QUALIFY row_number() OVER (PARTITION BY visit_id ORDER BY md5(prediction_id)) = 1
  ORDER BY started, visit_id
) TO '{target}' (HEADER, DELIMITER ',')"""

if __name__ == "__main__":
    duckdb.connect().execute(QUERY.format(source=sys.argv[1], target=sys.argv[2]))
