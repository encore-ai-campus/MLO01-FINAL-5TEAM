"""Train and compare a purchase candidate on a frozen snapshot without publishing it."""

import argparse
import json
from collections import Counter
from pathlib import Path

from threadpoolctl import threadpool_limits

from ml.conversion_model.data_prep.labels import CURRENT_LABEL_VERSION
from ml.conversion_model.data_prep.team_data import TeamSnapshot, load_samples
from ml.conversion_model.evaluation.candidate_decision import decision_record
from ml.conversion_model.evaluation.paired import paired_intervals
from ml.conversion_model.evaluation.session_metrics import evaluate
from ml.conversion_model.evaluation.session_order import ordered_predictions
from ml.conversion_model.models.lightgbm.predict import load_booster, predict_lightgbm
from ml.conversion_model.models.logistic.calibration import apply_calibration, validate_calibration
from ml.conversion_model.models.logistic.model import MODEL_FORMAT, LogisticModel, matrix, score_logistic
from ml.conversion_model.models.logistic.training.fit import fit_logistic
from ml.conversion_model.storage import digest, read_json, rows_hash, staging_directory, write_json
from ml.conversion_model.workflows.train_october import DEFAULT_CONFIG, SNAPSHOT_FILES, verify_scores
from ml.retraining.steps import conversion_run_decision, delta_versions, development_window, load_targets, run_inputs, utc, validate_training_input


def snapshot_hashes(folder):
    return {name: digest(folder / name) for name in SNAPSHOT_FILES}


def compare(rows, source, fixed, candidate_path, window, policy, *, minimum_visits_per_label=100):
    parsed = []
    for row in rows:
        prediction = row["event_id"]
        item = {**row, "prediction_id": prediction, "session_id": row["visit_id"], "sequence": row["source_record"]}
        # Older dev exports retain the session seq in the validated action list.
        actions = source.observations[prediction]["actions"]
        if "seq" in actions[0]:
            item["seq"] = max(a["seq"] for a in actions)
        parsed.append(item)
    order = ordered_predictions(parsed, session_field="session_id", source_field="sequence")
    # The older team evaluator accepts one numeric tie-breaker. Preserve the validated total order.
    for position, index in enumerate(order):
        parsed[index]["sequence"] = position

    model_path = Path(fixed["current"]["model"])
    current = LogisticModel.load(model_path)
    if current.model_format != MODEL_FORMAT:
        raise ValueError("Expected the six-input service model")
    probabilities = {name: [] for name in ("current", "candidate", "lightgbm")}
    if rows:
        inputs = matrix(rows)
        probabilities["candidate"] = score_logistic(read_json(candidate_path), inputs).tolist()
        probabilities["current"] = score_logistic(read_json(model_path), inputs).tolist()
        if "calibration" in fixed["current"]:
            calibration = read_json(Path(fixed["current"]["calibration"]))
            validate_calibration(calibration, current.artifact_sha256)
            probabilities["current"] = apply_calibration(probabilities["current"], calibration)
        tree = fixed["lightgbm"]
        probabilities["lightgbm"] = predict_lightgbm(load_booster(Path(tree["model"])),
                                                      read_json(Path(tree["preprocessor"])), rows)
    by_id = {name: {r["prediction_id"]: p for r, p in zip(parsed, values, strict=True)}
             for name, values in probabilities.items()}
    rates = read_json(Path(fixed["cart"]["rates"]))["cart_rates_without_with"]
    scores = evaluate(parsed, by_id, cart_rates_without_with=rates)
    counts = Counter(r["session_id"] for r in parsed)
    interval = paired_intervals(parsed, probabilities["candidate"], probabilities["current"],
                                weights=[1 / counts[r["session_id"]] for r in parsed])
    group = {"rows": scores["prediction_rows"], "purchase_visits": scores["purchase_sessions"],
             "nonpurchase_visits": scores["sessions"] - scores["purchase_sessions"],
             "models": {k: {"average_precision": v["session_weighted_ap"], "brier_score": v["session_weighted_brier"]}
                        for k, v in scores["models"].items()}}
    decision = decision_record(group, interval, current_key="current", candidate_key="candidate",
                               model_versions={"current": current.artifact_sha256, "candidate": digest(candidate_path)},
                               evaluation_period_utc=window, thresholds=policy,
                               minimum_visits_per_label=minimum_visits_per_label)
    decision["evaluation_days_with_data"] = len({(utc(r["event_time_utc"]) - utc(window[0])).days for r in parsed})
    return {"weighting": "equal_per_visit", "period_utc": window, "decision": decision,
            "counts": {"common_rows": len(parsed)}, "common_rows_sha256": rows_hash(rows),
            "evaluation": {"all": group, "session_scores": scores}}


def execute(spec, snapshot, samples, output, targets):
    if output.exists():
        raise FileExistsError(output)
    context = run_inputs(spec["request"], spec["quality_audit"], targets)
    if context["model"] != "conversion_model":
        raise ValueError("Expected a conversion_model run")
    fingerprints = snapshot_hashes(snapshot)
    if spec["export_sha256"] != fingerprints:
        raise ValueError("Team export differs from pinned snapshot")
    if context.get("replay_run_id") is not None:
        raise ValueError("A replay_run_id requires verified team prediction labels")
    training = spec["training"]
    if training["training_bps"] != {"logistic": 200} or training["validation_bps"] != 200:
        raise ValueError("Train the 2% logistic candidate with the same validation sample")
    start, end = development_window(*map(utc, training["training_period_utc"]))
    valid_start, valid_end = development_window(*map(utc, training["validation_period_utc"]))
    eval_start, eval_end = development_window(*map(utc, spec["evaluation_period_utc"]))
    if ("evaluation_period_utc" in context
            and tuple(map(utc, context["evaluation_period_utc"])) != (eval_start, eval_end)):
        raise ValueError("Purchase spec differs from the pinned evaluation period")
    if not start < end <= valid_start < valid_end <= utc(context["cutoff_utc"]) <= eval_start < eval_end:
        raise ValueError("Training or model selection reads beyond the frozen cutoff")
    snapshot_data = TeamSnapshot.load(snapshot)
    sample = load_samples(samples)[200]
    metadata = read_json(snapshot / "snapshot.json")
    if ("snapshot_id" in metadata and metadata["snapshot_id"] != context["snapshot_id"]
            or "delta_versions" in metadata and delta_versions(metadata) != context["delta_versions"]):
        raise ValueError("Team export refers to a different snapshot or Delta version")
    if (snapshot_data.input_version != "sequence-input-v1" or snapshot_data.label_version != CURRENT_LABEL_VERSION
            or ("sample" in metadata and metadata["sample"] != sample.identity())
            or eval_end > snapshot_data.complete_before):
        raise ValueError("Wrong input or label version, sample, or incomplete evaluation")
    rows, _ = snapshot_data.rows(sample, start, end)
    eligible = [row for row in rows if row["logistic_valid"]]
    validation, _ = snapshot_data.rows(sample, valid_start, valid_end)
    validation = [row for row in validation if row["logistic_valid"]]
    evaluated, _ = snapshot_data.rows(sample, eval_start, eval_end)
    evaluated = [row for row in evaluated if row["logistic_valid"] and row["lightgbm_valid"]]
    if any({r["label"] for r in split} != {0, 1} for split in (eligible, validation)):
        raise ValueError("Both labels required for fitting and model selection")
    sessions = [{r["visit_id"] for r in split} for split in (eligible, validation, evaluated)]
    if sessions[0] & sessions[1] or sessions[0] & sessions[2] or sessions[1] & sessions[2]:
        raise ValueError("Train, validation and evaluation share a session")
    evidence = validate_training_input(context, {
        "snapshot_id": context["snapshot_id"], "delta_versions": context["delta_versions"],
        "sample_bps": sample.basis_points, "sample_version": sample.version,
        "last_training_event_utc": max(utc(r["event_time_utc"]) for r in eligible).isoformat(),
        "last_label_confirmed_at_utc": max(utc(r["label_available_at_utc"]) for r in eligible).isoformat(),
    })
    fixed = spec["baseline_models"]
    if (set(fixed) != {"current", "lightgbm", "cart"} or set(fixed["lightgbm"]) != {"model", "preprocessor"}
            or set(fixed["cart"]) != {"rates"} or set(fixed["current"]) not in ({"model"}, {"model", "calibration"})):
        raise ValueError("Expected fixed current, LightGBM and cart comparison artifacts")
    baseline_hashes = {key: {role: digest(Path(file)) for role, file in entry.items()}
                       for key, entry in fixed.items()}
    if baseline_hashes != spec["baseline_sha256"]:
        raise ValueError("Baseline differs from the submitted files")
    with staging_directory(output.parent) as staging, threadpool_limits(limits=2):
        result = staging / "result"
        models = result / "candidate"
        models.mkdir(parents=True)
        path = models / "logistic.json"
        valid_x = matrix(validation)
        c = read_json(DEFAULT_CONFIG)["logistic_c"]
        fitted = fit_logistic(matrix(eligible), [r["label"] for r in eligible], valid_x,
                              [r["label"] for r in validation], path, regularization=(c,))
        LogisticModel.load(path)
        reloaded = verify_scores(score_logistic(fitted, valid_x), score_logistic(read_json(path), valid_x), "candidate")
        report = {"training_period_utc": training["training_period_utc"], "validation_period_utc": training["validation_period_utc"],
                  "snapshot_sha256": fingerprints, "input_version": snapshot_data.input_version,
                  "label_version": snapshot_data.label_version, "training_input": evidence,
                  "models": {"logistic": {"sha256": digest(path), "sample": sample.identity(), "selected_c": c,
                                          "train_rows": len(eligible), "validation_rows": len(validation),
                                          "validation_predictions": reloaded}}}
        write_json(models / "report.json", report)
        compared = compare(evaluated, snapshot_data, fixed, path, spec["evaluation_period_utc"], targets["T-RET-04"],
                           minimum_visits_per_label=targets["T-RET-02"]["conversion_sessions_per_label"])
        (result / "evaluation").mkdir()
        write_json(result / "evaluation" / "report.json", compared)
        if (snapshot_hashes(snapshot) != fingerprints or load_samples(samples)[200].identity() != sample.identity()
                or any(digest(Path(file)) != baseline_hashes[key][role]
                       for key, entry in fixed.items() for role, file in entry.items())):
            raise ValueError("Pinned inputs changed during execution")
        final = {"run_id": context["run_id"], "snapshot_id": context["snapshot_id"],
                 "cutoff_utc": context["cutoff_utc"], "training_input": evidence, "sample": sample.identity(),
                 "current_version": context["current_version"], "baseline_sha256": baseline_hashes,
                 "candidate_sha256": report["models"]["logistic"]["sha256"],
                 "decision": conversion_run_decision(
                     compared, targets, cutoff_utc=context["cutoff_utc"],
                     evaluation_period=spec["evaluation_period_utc"],
                     model_versions={"current": baseline_hashes["current"]["model"], "candidate": digest(path)},
                 ), "published": False}
        write_json(result / "decision.json", final)
        result.rename(output)
    return final


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for parameter in ("spec", "snapshot", "samples", "output"):
        cli.add_argument("--" + parameter, type=Path, required=True)
    cli.add_argument("--targets", type=Path)
    args = cli.parse_args()
    print(json.dumps(execute(read_json(args.spec), args.snapshot, args.samples, args.output,
                             load_targets(args.targets)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
