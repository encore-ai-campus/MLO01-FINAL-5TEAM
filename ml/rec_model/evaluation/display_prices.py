"""Review a pinned pre-limit comparison file; do not call the live API or the model."""

import argparse
from collections import Counter
import json
from pathlib import Path

from ml.conversion_model.storage import digest
from ml.rec_model.evaluation.comparison import compare_display_prices, product_ids
from ml.rec_model.inference import has_display_price, priced_items
from ml.rec_model.serving_selection import RULES, HYBRID
from ml.retraining.steps import utc


def compare_file(path, expected_sha256, *, basis):
    path = Path(path)
    modes = {"personalized": (RULES, HYBRID), "product_relations": ("item_neighbors",)}
    if basis not in modes or digest(path) != expected_sha256:
        raise ValueError("Invalid display surface or comparison file checksum")
    counts = Counter()

    def inputs():
        with path.open("rb") as stream:
            for line in stream:
                row = json.loads(line)
                if (row["recommendation_basis"] != basis or row["ranking_mode"] not in modes[basis]
                        or not isinstance(row["user"], str) or not row["user"].strip()):
                    raise ValueError("Unexpected recommendation context")
                ordered = product_ids(row, "ordered_ids", 100)
                product_ids(row, "candidate_ids", 100)
                product_ids(row, "ranked_ids", 10)
                catalog = row["catalog"]
                yield row, ordered, catalog
                if "response" in row:
                    response = row["response"]
                    actual = product_ids(response, "recommendations", 10)
                    expected = priced_items(map(str, ordered), catalog)[:10]
                    if (response["status"] != "ok" or response["is_fallback"] is not False
                            or response.get("fallback_reason") is not None or actual != expected
                            or int(utc(response["feature_read_at"]).timestamp()) != row["feature_read_at"]
                            or (basis == "personalized" and "recommendation_basis" not in response)
                            or response.get("recommendation_basis", basis) != basis
                            or any(response[k] != row[k] for k in (
                                "request_id", "ranking_mode", "rec_model_version", "retriever_version"))
                            or not isinstance(response["items"], list) or len(response["items"]) != len(actual)):
                        raise ValueError("Displayed recommendations differ from the pinned comparison")
                    for rank, (item, pid) in enumerate(zip(response["items"], actual), 1):
                        if (item["item_id"] != pid or type(item["rank"]) is not int or item["rank"] != rank
                                or not has_display_price(item["price"]) or item["price"] != catalog[pid]["price"]):
                            raise ValueError("Displayed rank or price differs from the replay catalog")
                    counts["responses"] += 1
                    counts["items"] += len(actual)

    report = compare_display_prices(inputs())
    if digest(path) != expected_sha256:
        raise ValueError("Display evidence changed during scoring")
    return {**report, "recommendation_basis": basis, "input_sha256": expected_sha256,
            "checked_responses": counts["responses"], "checked_response_items": counts["items"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--basis", choices=("personalized", "product_relations"), required=True)
    args = parser.parse_args()
    print(json.dumps(compare_file(args.input, args.sha256, basis=args.basis), indent=2, allow_nan=False))
