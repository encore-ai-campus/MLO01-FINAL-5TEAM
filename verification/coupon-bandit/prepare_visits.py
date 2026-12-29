"""구매 전환 예측 기록에서 모의 사용자를 만든다. 구매 확률은 실제 구매 비율에 맞게 보정한 값을 쓴다.

사용법: python prepare_visits.py <확정 예측 parquet> <출력 csv> <보정 결과 폴더>
세션마다 예측 한 건을 골라 그때의 구매 확률과 보던 상품의 가격만 남긴다. 고를 때는 예측 ID의 해시를 쓰므로 다시 돌려도 같다.
보정값은 앞 기간의 세션으로 만들고, 모의 사용자는 뒤 기간의 세션으로만 만든다.
"""
import csv
import json
import sys
from pathlib import Path

import duckdb
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ml.conversion_model.models.logistic.calibration import (
    apply_calibration,
    fit_calibration,
)

# conversion-2026.12.03-1 묶음에 든 로지스틱 모델 파일의 SHA-256. 이 묶음에는 보정값이 없다.
MODEL_SHA256 = "1c197410ff4f945daed603f4ab6e63a8ab625f31addcfcfc356df29425284d9b"
BANDS = ((0, 0.10, "10% 미만"), (0.10, 0.30, "10% 이상 30% 미만"), (0.30, 1.01, "30% 이상"), (0, 1.01, "전체"))

# 원본에 구매 기록이 빈 시간이 있는 11-14부터 11-17까지 시작한 세션은 어느 쪽에도 쓰지 않는다.
QUERY = """
SELECT prob, label::INT AS label, price, started >= TIMESTAMP '2019-11-18' AS late FROM (
  SELECT *, min(ts) OVER (PARTITION BY visit_id) AS started FROM read_parquet('{source}'))
WHERE price > 0 AND started >= TIMESTAMP '2019-11-01' AND started < TIMESTAMP '2019-12-01' AND NOT (started >= TIMESTAMP '2019-11-14' AND started < TIMESTAMP '2019-11-18')
QUALIFY row_number() OVER (PARTITION BY visit_id ORDER BY md5(prediction_id)) = 1
ORDER BY started, visit_id"""


def calibrate(probability, label, late):
    """앞 기간으로 보정값을 만들어 뒤 기간의 확률에 적용한다."""
    settings = fit_calibration(probability[~late], label[~late], MODEL_SHA256)
    return settings, np.array(apply_calibration(probability[late], settings))


def band_rows(probability, label, name):
    """확률 구간마다 예측 평균과 실제 구매 비율."""
    for low, high, band in BANDS:
        inside = (probability >= low) & (probability < high)
        yield [name, band, inside.sum(), f"{100 * probability[inside].mean():.2f}", f"{100 * label[inside].mean():.2f}"]


def main():
    source, target, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    rows = duckdb.connect().execute(QUERY.format(source=source)).fetchnumpy()
    raw, label, price, late = (np.asarray(rows[key]) for key in ("prob", "label", "price", "late"))
    raw, late = raw.astype(np.float64), late.astype(bool)
    settings, probability = calibrate(raw, label, late)
    np.savetxt(target, np.column_stack([probability, price[late]]), delimiter=",", header="probability,price", comments="", fmt="%.17g")
    out.mkdir(parents=True, exist_ok=True)
    record = {**settings, "fit_sessions": int((~late).sum()), "used_sessions": int(late.sum())}
    (out / "calibration.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    with open(out / "calibration.csv", "w", encoding="utf-8", newline="") as file:
        csv.writer(file, lineterminator="\n").writerows([
            ["확률", "구간", "세션 수", "예측 평균(%)", "실제 구매 비율(%)"],
            *band_rows(raw[late], label[late], "보정 전"), *band_rows(probability, label[late], "보정 뒤")])


if __name__ == "__main__":
    main()
