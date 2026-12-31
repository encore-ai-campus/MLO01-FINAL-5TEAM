"""Recommendation train/compare callbacks for the shared DAG's ML worker."""

from contextlib import ExitStack
from datetime import datetime, timezone
from dataclasses import asdict
import json
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from ml.retraining import feature_trial
from ml.retraining.steps import development_window, population_digest, recommendation_window, training_commit, utc, validate_training_input


COMPARISON_RECOMMENDATION_LIMIT = 10


def runtime(layout):
    """Use the existing ranker, rules and serving order of the selected source tree."""
    if layout == "dev":
        from ml.rec_model.ranking_training import FEATURES, PRICE_POLICY, fit_ranker
        from ml.rec_model.hybrid_replay import score_hybrid
        from audit_2pct import recent_scores
        from reco.pipeline import ranked_items
        def fit(rows, validation, settings):
            booster, _, stats = fit_ranker(rows, validation, settings)
            return booster, stats
    elif layout == "local":
        from ml.rec_model.contracts import FEATURES
        from ml.rec_model.price_inputs import PRICE_POLICY
        from ml.rec_model.models.lightgbm.training import train_ranker
        from ml.rec_model.models.lightgbm.hybrid_replay import score_hybrid
        from ml.rec_model.models.lightgbm.ranking import recent_scores
        from ml.rec_model.evaluation.metrics import ranked_items
        def fit(rows, validation, settings):
            return train_ranker(rows, validation, extended=False, settings=settings)
    else:
        raise ValueError("Unknown ML source layout")
    return FEATURES, PRICE_POLICY, fit, recent_scores, score_hybrid, ranked_items


def checked_query(q, names, policy, allowed_users):
    import numpy as np
    if (str(q["user"]) not in allowed_users or not q["request_id"] or q["price_policy"] != policy
            or q["feature_names"] != names or not q["retriever_version"]
            or not q["retriever_ready_at"] < q["as_of"] <= q["truth_final_at"]):
        raise ValueError("Query identity, sample, input policy or historical timing differs")
    x = q["features"]
    if (x.dtype != np.float32 or x.shape != (len(q["items"]), len(names)) or not np.isfinite(x).all()
            or len(set(q["items"])) != len(q["items"]) or len(q["items"]) > 100):
        raise ValueError("Expected up to 100 distinct candidates with ordered float32 inputs")


def reconstructed_query(q, layout, *, replay=None):
    """Verify provider arrays against the serving candidate path before fitting or scoring."""
    import numpy as np
    from ml.rec_model.price_inputs.team_training import prepare_team_training_request
    from ml.rec_model.data_prep.team_sessions import iter_team_events
    from ml.retraining.request_replay import EventPrefix, RequestReplay
    if layout == "dev":
        from ml.rec_model.price_policy import PriceState
        from ml.rec_model.hybrid_replay import attach_context
    else:
        from ml.rec_model.price_inputs import PriceState
        from ml.rec_model.models.lightgbm.hybrid_replay import attach_context
    evidence = q.get("team_input")
    if not isinstance(evidence, dict):
        raise ValueError("Missing team reconstruction input; offline arrays cannot train a serving candidate")
    rows = evidence["rows"]
    if not isinstance(rows, (list, tuple, EventPrefix)) or not rows:
        raise ValueError("Expected a frozen event prefix for team reconstruction")
    read_at = evidence.get("feature_read_at")
    event_id = q.get("event_id", q["request_id"])
    compact = isinstance(rows, EventPrefix)
    if compact:
        if layout != "dev":
            raise ValueError("Shared ML event prefixes require the dev source layout")
        replay = replay or RequestReplay(rows.history, evidence["config"])
        prior, rebuilt = replay.prepare(rows, event_id, evidence["neighbors"],
            browser_purchases=evidence["browser_purchases"], interest_batches=evidence["interest_batches"],
            feature_read_at=read_at)
    else:
        prior, rebuilt = prepare_team_training_request(
            rows, event_id, evidence["config"], evidence["neighbors"],
            browser_purchases=evidence["browser_purchases"], interest_batches=evidence["interest_batches"],
            feature_read_at=read_at)
    if (str(prior.user) != str(q["user"]) or prior.session_id != q.get("session_id")
            or prior.as_of != q["as_of"]):
        raise ValueError("Reconstructed request identity or read time differs")
    if not compact:
        state = PriceState(evidence["config"])
        request = None
        for event in iter_team_events(rows):
            if read_at is not None and event.ts > read_at:
                break
            state.observe(event)
            if event.event_id == event_id:
                request = event
                if read_at is None:
                    break
        attach_context(state, request, rebuilt)
    if (q["items"] != rebuilt["items"] or q.get("sources") != rebuilt["sources"]
            or not np.array_equal(q["features"], rebuilt["features"])
            or ("extra_features" in q and not np.array_equal(q["extra_features"], rebuilt["extra_features"]))):
        raise ValueError("Candidate IDs, order, sources or inputs differ from team reconstruction")
    # Bind even input changes which happen to produce the same feature matrix on this request.
    if compact:
        digest, schema = replay.evidence_digest(evidence, event_id), "ml-event-prefix-v2"
    else:
        raw = {**evidence, "rows": [[asdict(event), session] for event, session in rows],
               "interest_batches": [asdict(batch) for batch in evidence["interest_batches"]]}
        digest, schema = digest_json(raw), "inline-json-v1"
    return {**q, **rebuilt, "team_input_sha256": digest, "team_input_digest_version": schema}


def sample_ids(provider, context, expected_sha):
    users = provider.sample_users(context)
    if not users or any(not isinstance(user, str) or not user or user.strip() != user for user in users):
        raise ValueError("Expected frozen sample user IDs as strings")
    digest = sha256(("\n".join(sorted(set(users))) + "\n").encode()).hexdigest()
    if digest != expected_sha or len(users) != len(set(users)):
        raise ValueError("Sample user list checksum or uniqueness differs")
    return set(users)


def read_booster(path, checksum, names):
    import lightgbm as lgb
    content = path.read_bytes()
    if sha256(content).hexdigest() != checksum:
        raise ValueError("Recommendation ranker checksum differs")
    model = lgb.Booster(model_str=content.decode("utf-8"))
    if model.feature_name() != names:
        raise ValueError("Saved ranker feature order differs")
    return model


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def update_query_digest(digest, q, *, extra=False):
    header = [q[k] for k in ("request_id", "user", "as_of", "truth_final_at", "retriever_version",
                             "retriever_ready_at", "items")]
    header.extend([q.get("event_id", q["request_id"]), q["session_id"]])
    digest.update(json.dumps([header, sorted(q["truth"])], allow_nan=False).encode() + b"\n")
    digest.update(q["features"].tobytes(order="C"))
    digest.update(q["team_input_sha256"].encode() + b"\n")
    if extra:
        import numpy as np
        x = q["extra_features"]
        if x.shape != (len(q["items"]), 4) or x.dtype != np.float32 or not np.isfinite(x).all():
            raise ValueError("Expected four finite per-candidate context values for hybrid ordering")
        digest.update(x.tobytes(order="C"))


def digest_json(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def rankable_event_time(q):
    """Use the fitter's positive-and-negative group rule for input timing."""
    hits = len(set(q["items"]).intersection(q["truth"]))
    if not 0 < hits < len(q["items"]):
        return None
    raw = q.get("last_raw_session_event_utc")
    if not isinstance(raw, str):
        raise ValueError("Missing last raw session event for a rankable group")
    event = utc(raw)
    if not q["as_of"] <= event.timestamp() <= q["truth_final_at"]:
        raise ValueError("Last raw session event outside request/label bounds")
    return event


def fit_stream(provider, context, selected):
    """Read fitted requests one at a time when the provider can; candidate matrices need not be buffered."""
    stream = getattr(provider, "stream_fit_queries", None)
    if stream is not None:
        return stream(context, selected)
    training, validation, split_utc = provider.fit_queries(context, selected)
    rows = [(split, index, q) for split, part in (("training", training), ("validation", validation))
            for index, q in enumerate(part)]
    # Growing event prefixes let one replay serve every request.
    return split_utc, sorted(rows, key=lambda row: len(row[2].get("team_input", {}).get("rows", ())))


def checked_fit_timing(training, validation, split, cutoff, names, policy, users, *, input_hash=None):
    """Apply identical window and rankable-action checks in prepare and train."""
    if not training or not validation or not split < cutoff:
        raise ValueError("Need distinct training and early-stopping windows")
    queries = ((stage, index, q) for stage, rows in (("training", training), ("validation", validation))
               for index, q in enumerate(rows))
    return _checked_timing(queries, (split, cutoff), (names, policy, users), input_hash)


def _checked_fit_event(q, bounds, schema, seen, input_hash):
    checked_query(q, *schema)
    start, end = bounds
    if q["request_id"] in seen or not start <= q["as_of"] <= q["truth_final_at"] < end:
        raise ValueError("Duplicate request or unavailable training truth at window boundary")
    seen.add(q["request_id"])
    if input_hash is not None:
        update_query_digest(input_hash, q)
    event = rankable_event_time(q)
    if event is not None and input_hash is not None:
        input_hash.update(event.isoformat().encode() + b"\n")
    return event


def checked_stream_timing(queries, window, schema):
    """Check replay-order rows without computing a fit digest in the wrong order."""
    return _checked_timing(queries, window, schema, None)


def _checked_timing(queries, window, schema, input_hash):
    split, cutoff = window
    if not split < cutoff:
        raise ValueError("Need distinct training and early-stopping windows")
    bounds = {"training": (float("-inf"), split), "validation": (split, cutoff)}
    seen, present = set(), set()
    latest, requests = {}, {}
    for stage, index, q in queries:
        if stage not in bounds:
            raise ValueError("Expected a training or validation query")
        present.add(stage)
        event = _checked_fit_event(q, bounds[stage], schema, seen, input_hash)
        if event is not None:
            # The first row in the export wins equal timestamps, regardless of replay order.
            if stage not in latest or (event, -index) > latest[stage][:2]:
                latest[stage] = event, -index, q["request_id"]
            requests[stage] = max(requests.get(stage, q["as_of"]), q["as_of"])
        del q
    if present != bounds.keys():
        raise ValueError("Need distinct training and early-stopping windows")
    timing = {}
    for stage in bounds:
        if stage not in latest:
            raise ValueError(f"No rankable groups in {stage}")
        last_event, _, last_event_request_id = latest[stage]
        last_request = requests[stage]
        timing[stage] = {
            "last_fitted_request_time_utc": datetime.fromtimestamp(last_request, timezone.utc).isoformat(),
            "last_raw_session_event_for_rankable_groups_utc": last_event.isoformat(),
            "last_raw_event_request_id": last_event_request_id,
        }
    return timing


def validate_training_time(selected, timing):
    actual = timing["training"]["last_raw_session_event_for_rankable_groups_utc"]
    if utc(actual) != utc(selected["last_training_event_utc"]):
        raise ValueError("Reported training event differs from actual rankable training groups: "
                         f"reported={selected['last_training_event_utc']}, actual={actual}")


def verified_candidate(root, names, expected):
    record = json.loads((root / "training.json").read_bytes())
    version = record.pop("candidate_version")
    if version != digest_json(record) or any(record[key] != value for key, value in expected.items()):
        raise ValueError("Existing candidate belongs to different inputs or was modified")
    return version, record, read_booster(root / "ranker.txt", record["ranker_sha256"], names)


def file_sha(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


class RecommendationStages:
    """Bind a per-run scratch directory and the frozen query provider supplied to the worker."""

    def __init__(self, directory, provider, *, layout="dev", repeats=1000, seed=42, threads=1,
                 saved_candidate_directory=None):
        self.directory = Path(directory)
        self.provider = provider
        self.layout = layout
        self.repeats = repeats
        self.seed = seed
        self.threads = threads
        self.saved_candidate_directory = (Path(saved_candidate_directory)
                                          if saved_candidate_directory is not None else None)

    def train(self, context, selected, retriever):
        if self.saved_candidate_directory is not None:
            raise ValueError("A saved evaluation stage cannot train a model")
        import numpy as np
        from ml.retraining.request_replay import reconstruct_fit_rows
        commit = training_commit(context)
        validate_training_input(context, selected)
        if context["model"] != "rec_model" or not isinstance(retriever, str) or not retriever:
            raise ValueError("The recommendation stage needs a frozen candidate relation version")
        users = sample_ids(self.provider, context, selected["sample_user_list_sha256"])
        names, policy, fit, *_ = runtime(self.layout)
        split_utc, fit_rows = fit_stream(self.provider, context, selected)
        split = utc(split_utc).timestamp()
        cutoff = utc(context["cutoff_utc"]).timestamp()
        development_window(utc("2019-01-01T00:00:00Z"), utc(context["cutoff_utc"]))
        if not split < cutoff:
            raise ValueError("Need distinct training and early-stopping windows")
        training, validation = reconstruct_fit_rows(fit_rows, self.layout)
        input_hash = sha256()
        timing = checked_fit_timing(training, validation, split, cutoff, names, policy, users, input_hash=input_hash)
        validate_training_time(selected, timing)
        training_end = timing["training"]["last_raw_session_event_for_rankable_groups_utc"]
        if hasattr(self.provider, "verify_inputs"):
            self.provider.verify_inputs(context)
        self.directory.mkdir(parents=True, exist_ok=True)
        candidate = self.directory / "candidate"
        binding = {key: context[key] for key in ("run_id", "current_version", "sample_version", "snapshot_id",
                                                  "delta_versions", "cutoff_utc")}
        binding.update(retriever_version=retriever, features=names, price_policy=policy,
                       input_route="team", reconstruction="prepare_team_training_request",
                       team_input_digest_versions=sorted({q["team_input_digest_version"]
                                                          for q in (*training, *validation)}),
                       sample_user_list_sha256=selected["sample_user_list_sha256"], validation_start_utc=split_utc,
                       training_input_sha256=input_hash.hexdigest(), selection_sha256=digest_json(selected),
                       seed=self.seed, threads=self.threads, layout=self.layout,
                       code_version=commit, input_timing=timing, train_cutoff_time_utc=training_end)
        if feature_trial.isolated_run(context["run_id"]):
            binding["feature_trial"] = feature_trial.definition()
            training, binding["trial_training"] = feature_trial.training_arm(training, names)
            validation, binding["trial_validation"] = feature_trial.training_arm(validation, names)
        if candidate.exists():
            return verified_candidate(candidate, names, binding)[0]
        with TemporaryDirectory(dir=self.directory) as tmp:
            staged = Path(tmp) / "candidate"
            staged.mkdir()
            booster, fit_stats = fit(training, validation, {"seed": self.seed, "threads": self.threads})
            path = staged / "ranker.txt"
            path.write_bytes(booster.model_to_string().encode("utf-8"))
            digest = sha256(path.read_bytes()).hexdigest()
            restored = read_booster(path, digest, names)
            probe = next(q["features"][:128] for q in validation if q["items"])
            before = booster.predict(probe, num_threads=1)
            after = restored.predict(probe, num_threads=1)
            if not np.isfinite(before).all() or not np.array_equal(before, after):
                raise ValueError("Saved ranker scores changed on reload")
            if hasattr(self.provider, "verify_inputs"):
                self.provider.verify_inputs(context)
            receipt = {**binding, "ranker_sha256": digest, "fit": fit_stats,
                       "probe_distinct_scores": int(np.unique(before).size)}
            version = digest_json(receipt)
            write_json(staged / "training.json", {**receipt, "candidate_version": version})
            staged.rename(candidate)
        return version

    def compare(self, context, candidate):
        from ml.rec_model.evaluation.comparison import paired_interval, read_results
        from ml.retraining.request_replay import reconstruct_pairs
        names, policy, _, rules, hybrid, order = runtime(self.layout)
        from ml.retraining.evaluation_provenance import input_commit
        root = self.saved_candidate_directory or self.directory / "candidate"
        binding = {key: context[key] for key in ("run_id", "current_version", "sample_version", "snapshot_id",
                                                  "delta_versions", "cutoff_utc")}
        expected, receipt, new = verified_candidate(root, names, {**binding, "features": names, "price_policy": policy,
                                                                  "layout": self.layout, "input_route": "team",
                                                                  "reconstruction": "prepare_team_training_request",
                                                                  "code_version": input_commit(context)})
        if candidate != expected:
            raise ValueError("Comparison requested a different candidate")
        isolated = feature_trial.isolated_run(context["run_id"])
        if receipt.get("feature_trial") != (feature_trial.definition() if isolated else None):
            raise ValueError("Candidate feature definition differs from this worker")
        if "input_timing" not in receipt:
            raise ValueError("Candidate lacks verified raw training event evidence")
        current = self.provider.current_bundle(context)
        if current["version"] != context["current_version"] or current["mode"] not in {"rules", "hybrid"}:
            raise ValueError("Unexpected current recommendation bundle")
        old = None
        if current["mode"] == "hybrid":
            old = read_booster(Path(current["ranker_path"]), current["ranker_sha256"], names)
        users = sample_ids(self.provider, context, receipt["sample_user_list_sha256"])
        period = list(self.provider.evaluation_period(context))
        start, end = (ts.timestamp() for ts in recommendation_window(context, period))
        destination = self.directory / "evaluation"
        reuse = destination.exists()
        input_hash = sha256()
        trial_hash = sha256() if isolated else None
        with TemporaryDirectory(dir=self.directory) as tmp:
            staged = Path(tmp) / "evaluation"
            staged.mkdir()
            labels = ("old_rules", "new_rules", "old_bundle", "new_bundle")
            files = {label: staged / (label + ".jsonl") for label in labels}
            with ExitStack() as stack:
                sinks = {k: stack.enter_context(p.open("x", encoding="utf-8", newline="\n")) for k, p in files.items()}
                count = 0
                pairs = self.provider.evaluation_queries(context, current["retriever_version"],
                                                        receipt["retriever_version"])
                for base, trial in reconstruct_pairs(pairs, self.layout):
                    for q, version in ((base, current["retriever_version"]), (trial, receipt["retriever_version"])):
                        checked_query(q, names, policy, users)
                        update_query_digest(input_hash, q, extra=True)
                        if q["retriever_version"] != version:
                            raise ValueError("Invalid comparison relation")
                        if not start <= q["as_of"] <= q["truth_final_at"] < end:
                            raise ValueError("Evaluation request or truth outside frozen window")
                    if base["as_of"] != trial["as_of"] or base["truth_final_at"] != trial["truth_final_at"]:
                        raise ValueError("Evaluation arms refer to different request or label times")
                    if current["ready_at"] >= base["as_of"]:
                        raise ValueError("Current bundle was not ready before the request")
                    count += 1
                    scored_trial = trial
                    if isolated:
                        scored_trial = feature_trial.transformed(trial, names)
                        update_query_digest(trial_hash, scored_trial, extra=True)
                    if reuse:
                        continue
                    for key, q, ranker in (("old_rules", base, None), ("new_rules", trial, None),
                                           ("old_bundle", base, old), ("new_bundle", scored_trial, new)):
                        scores = rules(q) if ranker is None else hybrid(ranker, q)
                        line = {"request_id": q["request_id"], "user": q["user"], "candidate_ids": q["items"],
                                "ranked_ids": order(q, "ranker", scores, k=COMPARISON_RECOMMENDATION_LIMIT),
                                "eligible_purchase_ids": sorted(q["truth"])}
                        sinks[key].write(json.dumps(line, allow_nan=False) + "\n")
            if hasattr(self.provider, "verify_inputs"):
                self.provider.verify_inputs(context)
            binding = {"candidate": candidate, "current": {k: v for k, v in current.items() if k != "ranker_path"},
                       "period": period, "inputs": input_hash.hexdigest(), "repeats": self.repeats, "seed": self.seed}
            if isolated:
                binding["trial_features_sha256"] = trial_hash.hexdigest()
            output_names = [path.name for path in files.values()] + ["report.json"]
            if reuse:
                verification = json.loads((destination / "verification.json").read_bytes())
                if (verification["binding"] != binding
                        or verification["sha256"] != {name: file_sha(destination / name) for name in output_names}):
                    raise ValueError("Existing evaluation files or frozen inputs differ")
                return json.loads((destination / "report.json").read_bytes())
            if len({population_digest(path) for path in files.values()}) != 1:
                raise ValueError("Expected the same evaluation request/user/truth population")
            scored = {label: read_results(path, "ndcg", "ranked") for label, path in files.items()}
            report = {"run_id": context["run_id"], "candidate_version": candidate,
                      "current_version": current["version"], "evaluation_period_utc": period}
            for arm, left, right, metrics in (
                    ("relation", "new_rules", "old_rules", ("candidate_recall", "recall", "ndcg")),
                    ("ranking", "new_bundle", "new_rules", ("recall", "ndcg")),
                    ("bundle", "new_bundle", "old_bundle", ("candidate_recall", "recall", "ndcg"))):
                a, a_hash = scored[left]
                b, b_hash = scored[right]
                result = {"population_sha256": population_digest(files[left])}
                for metric in metrics:
                    result[metric] = {"metric": metric, "input_format": "ranked",
                                      "bootstrap": {"unit": "user", "seed": self.seed, "repeats": self.repeats},
                                      "requests": count, "requests_with_truth": sum(q["has_truth"] for q in a),
                                      "candidate_sha256": a_hash, "baseline_sha256": b_hash,
                                      "comparison": paired_interval(a, b, metric, self.repeats, self.seed)}
                report[arm] = result
            write_json(staged / "report.json", report)
            write_json(staged / "verification.json", {"binding": binding,
                                                       "sha256": {name: file_sha(staged / name) for name in output_names}})
            staged.rename(destination)
        return report
