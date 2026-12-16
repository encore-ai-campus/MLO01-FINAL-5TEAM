"""Package the evaluated ranking choice with the exact candidate model bytes."""

from hashlib import sha256
import json
import math

from ml.rec_model.serving_selection import HYBRID, MODES, RULES, checksum, selected_mode

SELECTION_FILE = "serving-selection.json"
COMPARISON_FILE = "ranking-comparison.json"
SELECTION_FILES = {SELECTION_FILE, COMPARISON_FILE}


def encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _selection(proof, comparison_sha256):
    from ml.rec_model.evaluation.ranking_modes import decision

    require(proof.get("scope") == "retraining_ranking_comparison", "Unknown retraining ranking comparison")
    report = proof["comparison"]
    require(all(isinstance(report.get(key), str) and report[key].strip()
                for key in ("run_id", "candidate_version", "current_version")), "Missing ranking comparison identity")
    ranking = report["ranking"]
    rows = [ranking[key] for key in ("ndcg", "recall")]
    population = checksum(ranking["population_sha256"])
    identities = []
    for metric, row in zip(("ndcg", "recall"), rows):
        paired = row["comparison"]
        requests, labelled = row["requests"], row["requests_with_truth"]
        users = paired["users"]
        require(row["metric"] == metric and row["input_format"] == "ranked"
                and row["bootstrap"]["unit"] == paired["unit"] == "user", "Ranking comparison method differs")
        require(type(requests) is int and type(labelled) is int and 0 <= labelled <= requests
                and type(users) is int and 0 <= users <= labelled, "Invalid ranking comparison counts")
        interval = paired["ci95"]
        require(isinstance(interval, list) and len(interval) == 2, "Invalid ranking confidence interval")
        values = [paired["mean_delta"], *interval]
        require((users < 2 and values == [None, None, None]) or
                (users >= 2 and all(type(value) in (int, float) and math.isfinite(value)
                                   and -1 <= value <= 1 for value in values)
                 and interval[0] <= interval[1]), "Invalid ranking comparison values")
        identities.append((requests, labelled, users, checksum(row["candidate_sha256"]),
                           checksum(row["baseline_sha256"]), row["bootstrap"], population))
    require(identities[0] == identities[1], "Ranking metrics use different files or populations")
    choice = decision(rows[0]["comparison"], rows[1]["comparison"], proof["targets"]["T-RET-05"],
                      purchase_requests=rows[0]["requests_with_truth"],
                      minimum_requests=proof["targets"]["T-RET-02"]["rec_purchase_requests"])["decision"]
    mode = RULES if choice == "keep_rules" else HYBRID
    return {"scope": "evaluated_serving_ranking_selection", "decision": choice,
            "mode": MODES[mode], "ranking_mode": mode, "comparison_sha256": comparison_sha256,
            "model_sha256": checksum(proof["model_sha256"]),
            "policy_sha256": checksum(proof["policy_sha256"]),
            "retriever_version": proof["retriever_version"],
            "rec_model_version": report["candidate_version"]}


def selection_artifacts(context, report, model_data, policy_data, retriever_version):
    require((report.get("run_id"), report.get("candidate_version"), report.get("current_version")) ==
            (context["run_id"], context["candidate_version"], context["current_version"]),
            "Ranking selection comparison refers to another run or candidate")
    proof = {"scope": "retraining_ranking_comparison", "comparison": report,
             "targets": {key: context["targets"][key] for key in ("T-RET-02", "T-RET-05")},
             "model_sha256": sha256(model_data).hexdigest(), "policy_sha256": sha256(policy_data).hexdigest(),
             "retriever_version": retriever_version}
    comparison = encode(proof)
    selection = _selection(proof, sha256(comparison).hexdigest())
    files = {"ranker.txt": model_data, "policy.json": policy_data,
             SELECTION_FILE: encode(selection), COMPARISON_FILE: comparison}
    validate_selection_artifacts(files, retriever_version)
    return {key: files[key] for key in sorted(SELECTION_FILES)}


def validate_selection_artifacts(files, retriever_version):
    """Recompute the frozen decision and reject corrupt or mixed candidate components."""
    require(SELECTION_FILES <= files.keys(), "Incomplete bundled ranking selection")
    proof = json.loads(files[COMPARISON_FILE])
    selection = json.loads(files[SELECTION_FILE])
    expected = _selection(proof, sha256(files[COMPARISON_FILE]).hexdigest())
    require(selection == expected, "Bundled ranking selection differs from its evaluated decision")
    selected_mode(selection, json.loads(files["policy.json"]),
                  model_sha256=sha256(files["ranker.txt"]).hexdigest(),
                  policy_sha256=sha256(files["policy.json"]).hexdigest(), retriever_version=retriever_version)
    return selection
