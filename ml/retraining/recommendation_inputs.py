"""ML adapter for frozen team exports; never invent sessions, labels or read clocks.

The manifest is ML run configuration, not a new data-pipeline table contract.
Each request references its exact visible event prefix and provided purchase truth.
"""

from datetime import datetime, timedelta, timezone
import json
import os
import re
from pathlib import Path
from types import MappingProxyType

from ml.retraining.recommendation_stages import file_sha
from ml.retraining.steps import utc, validate_training_input


def _timestamp(value):
    if isinstance(value, datetime):
        value = value.isoformat()
    # fromisoformat silently truncates fractions longer than six digits.
    if not isinstance(value, str) or re.search(r"[.,]\d{7}", value):
        raise ValueError("Expected a UTC time with at most microsecond precision")
    return utc(value).timestamp()


def instant(value):
    seconds = _timestamp(value)
    if not seconds.is_integer():
        raise ValueError("Recommendation Event requires integral UTC seconds; do not truncate timestamps")
    return int(seconds)


def interest_batches(rows):
    """Keep the seed boundary only when the export explicitly identifies it."""
    from ml.rec_model.price_inputs.team_training import InterestBatch
    from ml.retraining.request_replay import SeedInterestBatch

    if not isinstance(rows, list):
        raise ValueError("Expected a list of interest batches")
    batches = []
    cutoffs = set()
    seed = None
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Expected an interest batch record")
        cutoff = instant(row.get("cutoff_utc"))
        published = _timestamp(row.get("available_at_utc"))
        if cutoff in cutoffs or cutoff % 86400 or published < cutoff:
            raise ValueError("Invalid or duplicate daily interest cutoff")
        cutoffs.add(cutoff)
        initial = row.get("seed_input", False)
        if type(initial) is not bool or (initial and seed is not None):
            raise ValueError("Expected at most one explicit interest seed")
        if initial:
            seed = cutoff
        batch = SeedInterestBatch if initial else InterestBatch
        batches.append(batch(cutoff, int(published) if published.is_integer() else published))
    if seed is not None and seed != min(cutoffs):
        raise ValueError("Initial interest must precede daily interest")
    return batches


def identifier(value, field):
    # The existing REES46 model uses numeric product/user keys internally.
    # Accept team string IDs without silently collapsing e.g. '001' to '1'.
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError(f"Invalid {field}")
    converted = int(value)
    if str(converted) != str(value) or converted < 0:
        raise ValueError(f"Unsupported noncanonical numeric {field}")
    return converted


class FrozenRecommendationInputs:
    def __init__(self, manifest, checksum, output_root):
        self.path, self.checksum = Path(manifest).resolve(), checksum
        self.output_root = Path(output_root)
        if not self.output_root.is_absolute():
            raise ValueError("Expected an absolute shared ML output root")
        self._used_artifacts, self._relations = {}, {}
        self._history = None
        self.spec = self.read_json({"path": str(self.path), "sha256": checksum})

    def verified_path(self, artifact):
        path = Path(artifact["path"])
        if not path.is_absolute():
            path = self.path.parent / path
        if file_sha(path) != artifact["sha256"]:
            raise ValueError(f"Input checksum differs: {path.name}")
        self._used_artifacts[path.resolve()] = artifact["sha256"]
        return path

    def verify_inputs(self, context):
        """Recheck bytes at stage boundaries, including files whose parsed values are reused."""
        if context.get("input_format") is not None:
            from ml.retraining.parquet_quality import gate_audit
            gate_audit(context)
        self.sample_users(context)
        for path, checksum in tuple(self._used_artifacts.items()):
            if file_sha(path) != checksum:
                raise ValueError(f"Input checksum differs: {path.name}")

    def history(self, context):
        from ml.retraining.request_replay import EventHistory
        self.verify_inputs(context)
        if self._history is None:
            self._history = EventHistory(self.event_rows(context))
        return self._history

    def read_json(self, artifact):
        return json.loads(self.verified_path(artifact).read_bytes())

    def records(self, artifact):
        path = self.verified_path(artifact)
        if path.suffix == ".parquet":
            import pyarrow as pa
            import pyarrow.parquet as pq
            source = pq.ParquetFile(path)
            # Spark exports UTC timestamp columns without an Arrow timezone.
            # Interpret only explicitly named *_utc timestamp fields as UTC;
            # retain their instant and never rewrite the supplied Parquet.
            utc_columns = {field.name for field in source.schema_arrow
                           if field.name.endswith("_utc") and pa.types.is_timestamp(field.type)}
            epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
            for batch in source.iter_batches(batch_size=8192):
                columns, converted = {}, set()
                for field, column in zip(batch.schema, batch.columns):
                    if field.name in utc_columns and field.type.tz in (None, "UTC", "Etc/UTC"):
                        # Arrow's scalar timezone conversion is expensive on monthly exports.
                        # Preserve integer ticks exactly; never round sub-microsecond input.
                        ticks = column.cast(pa.int64()).to_pylist()
                        if field.type.unit == "ns":
                            if any(value is not None and value % 1000 for value in ticks):
                                raise ValueError("UTC Parquet timestamp has unsupported nanosecond precision")
                            micros = [None if value is None else value // 1000 for value in ticks]
                        else:
                            scale = {"s": 1000000, "ms": 1000, "us": 1}[field.type.unit]
                            micros = [None if value is None else value * scale for value in ticks]
                        columns[field.name] = [None if value is None else
                            (epoch + timedelta(microseconds=value)).isoformat() for value in micros]
                        converted.add(field.name)
                    else:
                        # Retain Python lists and exact integers in non-timestamp fields.
                        columns[field.name] = column.to_pylist()
                for index in range(batch.num_rows):
                    row = {name: values[index] for name, values in columns.items()}
                    for name in utc_columns - converted:
                        value = row[name]
                        if value is None:
                            continue
                        if getattr(value, "nanosecond", 0):
                            raise ValueError("UTC Parquet timestamp has unsupported nanosecond precision")
                        if value.tzinfo is None:
                            value = value.replace(tzinfo=timezone.utc)
                        if value.utcoffset() != timedelta(0):
                            raise ValueError("Expected a UTC Parquet timestamp")
                        row[name] = value.isoformat()
                    yield row
        elif path.suffix == ".jsonl":
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    if line.strip():
                        yield json.loads(line)
        else:
            raise ValueError("Expected a Parquet or JSONL export")

    def bound(self, context):
        self.verified_path({"path": str(self.path), "sha256": self.checksum})
        from ml.retraining.frozen_input import source_context
        if "ml_input_binding" in context:
            from ml.retraining.model_inputs import verify_model_context
            verify_model_context(context, expected_manifest={"path": str(self.path), "sha256": self.checksum})
        context = source_context(context)
        expected = self.spec["binding"]
        keys = ("snapshot_id", "delta_versions", "sample_version", "cutoff_utc", "current_version")
        if context.get("input_format") is not None:
            keys = ("snapshot_id", "input_format", "source_files", "quality_receipt",
                    "sample_version", "cutoff_utc", "current_version")
        for key in keys:
            if expected[key] != context[key]:
                raise ValueError(f"ML input manifest belongs to another {key}")

    def sample_users(self, context):
        from ml.rec_model.input_contract import team_users
        self.bound(context)
        users, identity, _ = team_users(self.verified_path(self.spec["sample_manifest"]))
        if identity["version"] != context["sample_version"]:
            raise ValueError("Shared sample version differs")
        return users

    def _selected_input(self, context, rows=None):
        from ml.retraining.cutoff_inputs import MODE
        from ml.retraining.recommendation_stages import sample_ids
        from ml.retraining.frozen_input import source_context, bind_selection
        self.bound(context)
        selected = {**self.spec["selection"], "input_manifest_sha256": self.checksum,
                    "relation_data_version": self.checksum}
        validate_training_input(source_context(context), selected)
        selected = bind_selection(context, selected)
        validate_training_input(context, selected)
        sample_ids(self, context, selected["sample_user_list_sha256"])
        if context.get("input_mode") == MODE:
            if rows is None:
                rows = self.requests()
            selected["evaluation_counts"] = {"requests_with_truth": sum(
                1 for row in rows if row["split"] == "evaluation" and row["eligible_purchase_ids"])}
        return selected

    def training_input(self, context):
        from reco.core import FEATURES
        from ml.rec_model.price_policy import PRICE_POLICY
        from ml.retraining.cutoff_inputs import MODE
        from ml.retraining.recommendation_stages import checked_stream_timing, validate_training_time
        from ml.retraining.steps import development_window
        rows = self.requests()
        selected = self._selected_input(context, rows)
        development_window(utc("2019-01-01T00:00:00Z"), utc(context["cutoff_utc"]))
        queries = self._stream_fit_queries(context, rows, preflight=context.get("input_mode") == MODE)
        window = instant(self.spec["validation_start_utc"]), instant(context["cutoff_utc"])
        timing = checked_stream_timing(queries, window, (FEATURES, PRICE_POLICY, set(self.sample_users(context))))
        validate_training_time(selected, timing)
        self.verify_inputs(context)
        return selected

    def publication(self, context):
        self.bound(context)
        return self.spec["publication"]

    def event_rows(self, context, *, evaluation=False):
        from ml.retraining.replay_sources import event_stream
        from reco.core import Event
        from ml.rec_model.data_prep.team_sessions import prepare_team_sessions
        users = self.sample_users(context)
        rows, seen = [], set()
        for row in event_stream(self, context, evaluation):
            required = {"event_id", "event_time_utc", "source_file", "source_row", "session_id",
                        "raw_session_id", "user_id", "product_id", "event_type", "price"}
            if missing := required.difference(row):
                raise ValueError(f"Missing team event fields: {sorted(missing)}")
            if (not isinstance(row["event_id"], str) or not row["event_id"] or row["event_id"] in seen
                    or str(row["user_id"]) not in users):
                raise ValueError("Duplicate/invalid event ID or event outside the shared sample")
            if type(row["source_row"]) is not int or row["source_row"] < 0 or not row["source_file"]:
                raise ValueError("Invalid source_file/source_row")
            seen.add(row["event_id"])
            category = row.get("category_code")
            if not category and row.get("category_id") is not None:
                category = str(row["category_id"])
            event = Event(row["event_id"], instant(row["event_time_utc"]), row["source_row"],
                          row["source_file"], identifier(row["user_id"], "user_id"),
                          identifier(row["product_id"], "product_id"),
                          {"view": 0, "cart": 1, "purchase": 2}[row["event_type"]],
                          category or None, row.get("brand") or None, row["price"], row["raw_session_id"])
            rows.append((event, row["session_id"]))
        events, _ = prepare_team_sessions(rows)
        return [(event, event.session) for event in events]

    def requests(self):
        return list(self._request_rows())

    def _request_rows(self):
        """Validate every split in export order, even after the last evaluation request."""
        seen = set()
        required = {"request_id", "event_id", "user_id", "session_id", "split", "visible_event_count",
                    "read_at_utc", "truth_final_at_utc", "eligible_purchase_ids",
                    "last_raw_session_event_utc", "browser_purchase_ids", "retriever_version"}
        from ml.retraining.replay_sources import request_stream
        for row in request_stream(self):
            if missing := required.difference(row):
                raise ValueError(f"Missing ML request evidence: {sorted(missing)}")
            if (not isinstance(row["request_id"], str) or not row["request_id"] or row["request_id"] in seen
                    or row["split"] not in {"training", "validation", "evaluation"}):
                raise ValueError("Duplicate/invalid request ID or request split")
            for key in ("eligible_purchase_ids", "browser_purchase_ids"):
                if not isinstance(row[key], list) or len(set(row[key])) != len(row[key]):
                    raise ValueError(f"Expected a distinct product ID list: {key}")
                for item in row[key]:
                    identifier(item, "product_id")
            seen.add(row["request_id"])
            yield row

    def relation(self, version, context):
        from ml.rec_model.relation_provenance import read_generation_report, relation_times
        from ml.retraining.recommendation_relations import checked_export
        key = (context["run_id"], version)
        if key in self._relations:
            return self._relations[key]
        known = self.spec["relations"].get(version)
        if known is not None:
            neighbors = self.read_json(known["neighbors"])
            ready = instant(known.get("ready_at_utc"))
            boundary = instant(known["data_cutoff_utc"])
        else:
            root = self.output_root / context["run_id"] / "rec_model" / "relations"
            bundle, manifest = checked_export(root, self.checksum, instant(context["cutoff_utc"]))
            if manifest["retriever_version"] != version:
                raise ValueError("Unknown or changed candidate relation")
            marker = root / "result.json"
            self._used_artifacts[marker.resolve()] = file_sha(marker)
            for name in ("manifest.json", "export_report.json", "item_neighbors.csv"):
                path = bundle / name
                self._used_artifacts[path.resolve()] = file_sha(path)
            cutoff, _ = relation_times(manifest, read_generation_report(bundle))
            boundary = int(cutoff.timestamp())
            neighbors = self.read_json({"path": str(bundle / "neighbors.json"),
                                        "sha256": manifest["checksums"]["neighbors.json"]})
            # Explicit replay-clock availability for the frozen comparison, not wall-clock DB readiness.
            ready = instant(self.spec["candidate_relation_ready_at_utc"])
        if ready < boundary:
            raise ValueError("Relation availability precedes its data cutoff")
        result = MappingProxyType({identifier(item, "product_id"): tuple((identifier(p, "product_id"), float(s))
                    for p, s in pairs) for item, pairs in neighbors.items()}), ready
        self._relations[key] = result
        return result

    def query(self, row, events, relation, context, *, replay=None):
        from reco.core import FEATURES
        from ml.rec_model.price_policy import PRICE_POLICY
        from ml.retraining.request_replay import EventHistory, RequestReplay
        history = events if isinstance(events, EventHistory) else EventHistory(events)
        count = row["visible_event_count"]
        prefix = history.prefix(count)
        clock = instant(row["read_at_utc"])
        if prefix[-1][0].ts > clock:
            raise ValueError("Visible prefix contains a future event")
        policy = self.spec["publication"]["policy"]
        neighbors, ready = self.relation(relation, context)
        if ready >= clock:
            raise ValueError("Relation was not available before the request")
        source = self.spec.get("evaluation_source", self.spec) if row.get("split") == "evaluation" else self.spec
        batches = interest_batches(source.get("interest_batches"))
        purchased = [identifier(p, "product_id") for p in row["browser_purchase_ids"]]
        replay = replay or RequestReplay(history, policy)
        prior, query = replay.prepare(prefix, row["event_id"], neighbors,
            browser_purchases=purchased, interest_batches=batches, feature_read_at=clock)
        if prior.session_id != row["session_id"] or str(prior.user) != str(row["user_id"]):
            raise ValueError("Request identity differs from its team session/event")
        query.update(request_id=row["request_id"], event_id=row["event_id"], session_id=prior.session_id,
            user=prior.user, as_of=clock, truth_final_at=instant(row["truth_final_at_utc"]),
            truth={identifier(p, "product_id") for p in row["eligible_purchase_ids"]},
            last_raw_session_event_utc=row["last_raw_session_event_utc"], retriever_version=relation,
            retriever_ready_at=ready, feature_names=FEATURES, price_policy=PRICE_POLICY,
            team_input={"rows": prefix, "config": policy, "neighbors": neighbors,
                        "browser_purchases": purchased, "interest_batches": batches, "feature_read_at": clock})
        return query

    def _check_comparison(self, context, events, rows):
        """Check the current side of a cutoff comparison before either worker starts."""
        from math import isfinite
        from reco.cf import training_bounds
        from reco.core import FEATURES
        from ml.rec_model.price_policy import PRICE_POLICY
        from ml.retraining.recommendation_stages import checked_query, read_booster
        from ml.retraining.request_replay import RequestReplay
        from ml.retraining.steps import recommendation_window

        policy = self.spec["publication"]["policy"]
        for key in ("cf_block_items", "cf_max_items", "cf_min_users", "neighbors_per_item"):
            if type(policy.get(key)) is not int or policy[key] <= 0:
                raise ValueError(f"{key} must be a positive integer")
        weights = policy.get("cf_weights")
        if (not isinstance(weights, list) or len(weights) != 3
                or any(type(w) not in (int, float) or not isfinite(w) or w < 0 for w in weights)
                or not any(weights)):
            raise ValueError("Expected three nonnegative CF action weights with at least one positive weight")
        training_bounds(instant(context["cutoff_utc"]), policy)

        bundle = self.spec.get("current_bundle")
        if (not isinstance(bundle, dict) or bundle.get("version") != context["current_version"]
                or bundle.get("mode") not in ("rules", "hybrid")
                or not isinstance(bundle.get("retriever_version"), str)
                or not bundle["retriever_version"].strip()
                or bundle["retriever_version"] not in self.spec["relations"]
                or not bundle.get("ready_at_utc")
                or (bundle["mode"] == "hybrid" and not isinstance(bundle.get("ranker"), dict))):
            raise ValueError("Missing or inconsistent current recommendation bundle")
        if bundle["mode"] == "hybrid" and not {"path", "sha256"} <= bundle["ranker"].keys():
            raise ValueError("Missing current ranker reference")
        current = self.current_bundle(context)
        if current["mode"] == "hybrid":
            read_booster(Path(current["ranker_path"]), current["ranker_sha256"], FEATURES)
        version = current["retriever_version"]
        self.relation(version, context)
        start, end = (t.timestamp() for t in recommendation_window(context, self.evaluation_period(context)))
        users = set(self.sample_users(context))
        replay = RequestReplay(events, policy)
        ready = None
        for row in rows:
            if row["split"] != "evaluation":
                continue
            if ready is None:
                if not self.spec.get("candidate_relation_ready_at_utc"):
                    raise ValueError("Missing candidate relation readiness")
                ready = instant(self.spec["candidate_relation_ready_at_utc"])
                if ready < instant(context["cutoff_utc"]):
                    raise ValueError("Candidate relation availability precedes cutoff")
            query = self.query(row, events, version, context, replay=replay)
            checked_query(query, FEATURES, PRICE_POLICY, users)
            if not start <= query["as_of"] <= query["truth_final_at"] < end:
                raise ValueError("Evaluation request or truth outside frozen window")
            if max(current["ready_at"], ready) >= query["as_of"]:
                raise ValueError("Recommendation bundle or relation not ready before request")

    def fit_queries(self, context, selected, *, preflight=False):
        rows = self.requests()
        if selected != self._selected_input(context, rows):
            raise ValueError("Selected training input changed")
        return self._fit_queries(context, rows, preflight=preflight)

    def stream_fit_queries(self, context, selected):
        rows = self.requests()
        if selected != self._selected_input(context, rows):
            raise ValueError("Selected training input changed")
        return self.spec["validation_start_utc"], self._stream_fit_queries(context, rows, preflight=False)

    def _evaluation_history(self, context):
        if "evaluation_source" not in self.spec:
            return self.history(context)
        from ml.retraining.request_replay import EventHistory
        self.verify_inputs(context)
        return EventHistory(self.event_rows(context, evaluation=True))

    def _fit_replay(self, context, rows, preflight):
        from ml.retraining.request_replay import RequestReplay
        if preflight:
            self._check_comparison(context, self._evaluation_history(context), rows)
        events = self.history(context)
        rows = [row for row in rows if row["split"] in ("training", "validation")]
        return rows, events, RequestReplay(events, self.spec["publication"]["policy"])

    def _stream_fit_queries(self, context, rows, *, preflight):
        """Keep export positions for tie breaking without buffering candidate matrices."""
        rows, events, replay = self._fit_replay(context, rows, preflight)
        for index in self._replay_order(rows, events):
            row = rows[index]
            yield row["split"], index, self.query(row, events, row["retriever_version"], context, replay=replay)
        self.verify_inputs(context)

    def _fit_queries(self, context, rows, *, preflight):
        rows, events, replay = self._fit_replay(context, rows, preflight)
        partitions = {"training": [], "validation": []}
        queries = self.ordered_queries(rows, events, context, replay)
        for row, query in zip(rows, queries):
            partitions[row["split"]].append(query)
        self.verify_inputs(context)
        return partitions["training"], partitions["validation"], self.spec["validation_start_utc"]

    @staticmethod
    def _replay_order(rows, events):
        for row in rows:
            events.prefix(row["visible_event_count"])
        return sorted(range(len(rows)), key=lambda i: rows[i]["visible_event_count"])

    def ordered_queries(self, rows, events, context, replay, *, versions=None):
        """Replay each global event once; preserve export order for fitting/evaluation."""
        output = [None] * len(rows)
        for index in self._replay_order(rows, events):
            row = rows[index]
            if versions is None:
                output[index] = self.query(row, events, row["retriever_version"], context, replay=replay)
            else:
                output[index] = tuple(self.query(row, events, version, context, replay=replay) for version in versions)
        return output

    def build_relations(self, context, selected, output):
        from ml.retraining.recommendation_relations import export_relations
        if selected != self.training_input(context):
            raise ValueError("Selected relation input changed")
        expected = self.output_root / context["run_id"] / "rec_model" / "relations"
        if Path(output).resolve() != expected.resolve():
            raise ValueError("Relation output must belong to this ML run")
        bundle = export_relations(self.history(context).rows, self.publication(context)["policy"],
                                  instant(context["cutoff_utc"]), output, self.checksum)
        self.verify_inputs(context)
        return bundle

    def current_bundle(self, context):
        self.bound(context)
        current = dict(self.spec["current_bundle"])
        current["ready_at"] = instant(current.pop("ready_at_utc"))
        if current["mode"] == "hybrid":
            artifact = current.pop("ranker")
            current.update(ranker_path=str(self.verified_path(artifact)), ranker_sha256=artifact["sha256"])
        return current

    def evaluation_period(self, context):
        self.bound(context)
        return self.spec["evaluation_period_utc"]

    def evaluation_queries(self, context, previous, proposed):
        from ml.retraining.request_replay import RequestReplay
        events = self._evaluation_history(context)
        replay = RequestReplay(events, self.spec["publication"]["policy"])
        # Keep export order, but retain only the current pair of candidate matrices.
        # RequestReplay resets safely if a supplied prefix moves backwards.
        for row in self._request_rows():
            if row["split"] != "evaluation":
                continue
            with replay.evaluation_pair():
                pair = tuple(self.query(row, events, version, context, replay=replay)
                             for version in (previous, proposed))
            yield pair
            del pair
        self.verify_inputs(context)

    def serving_evidence(self, context):
        self.bound(context)
        location = self.spec.get("serving_check_path")
        if not location:
            return {}
        path = Path(location)
        if not path.is_absolute():
            path = self.path.parent / path
        if not path.exists():
            return {}
        record = json.loads(path.read_bytes())
        if record.get("run_id") != context["run_id"]:
            raise ValueError("Service check belongs to another run")
        return record

    def live_feature_version(self, context):
        return self.serving_evidence(context).get("live_feature_version")

    def serving_validation_passed(self, context, candidate, registration):
        evidence = self.serving_evidence(context)
        if evidence.get("checked_at_utc") is not None:
            utc(evidence["checked_at_utc"])
        return (evidence.get("status") == "pass" and evidence.get("rec_model_version") == candidate
                and bool(evidence.get("retriever_version"))
                and evidence.get("retriever_version") == registration.get("retriever_version")
                and evidence.get("checked_at_utc") is not None)


def create_inputs(*, manifest=None, output_root=None):
    if manifest is not None:
        return FrozenRecommendationInputs(manifest["path"], manifest["sha256"], output_root)
    return FrozenRecommendationInputs(os.environ["ML_RECOMMENDATION_INPUT_MANIFEST"],
        os.environ["ML_RECOMMENDATION_INPUT_SHA256"], os.environ["ML_RETRAINING_OUTPUT_ROOT"])
