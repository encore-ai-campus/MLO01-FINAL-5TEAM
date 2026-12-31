"""Bound preparation memory without changing the model's fitting order or timing rules."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import weakref

from ml.retraining import recommendation_stages as stages
from ml.retraining.request_replay import FIT_FIELDS, reconstruct_fit_rows, reconstruct_many
from ml.retraining.tests import test_recommendation_inputs as fixtures


class StreamingPreparationTests(unittest.TestCase):
    def setUp(self):
        case = fixtures.FrozenInputTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case = case
        self.window = case.fixture.split, case.fixture.cutoff

    def test_previous_candidate_arrays_are_released_before_the_next_batch(self):
        provider = self.case.inputs
        original = provider.query
        arrays = []

        def track(*args, **kwargs):
            query = original(*args, **kwargs)
            arrays.append(weakref.ref(query["features"]))
            self.assertLessEqual(sum(ref() is not None for ref in arrays), 2)
            return query

        provider.query = track
        provider.training_input(self.case.context)
        self.assertEqual(len(arrays), 52)
        self.assertFalse(any(ref() is not None for ref in arrays))

    def test_training_holds_one_provider_query_at_a_time_and_fits_the_same_ranker(self):
        provider, ctx = self.case.inputs, self.case.context
        selected = provider.training_input(ctx)
        fitted, expected = [], []

        def fit(sink):
            return lambda training, validation, settings: sink.append(
                [(q["request_id"], q["items"], q["team_input_sha256"], q["features"].tobytes())
                 for q in (*training, *validation)]) or original_fit(training, validation, settings)

        runtime = stages.runtime
        original_fit = runtime("dev")[2]
        original, alive = provider.query, []

        def track(*args, **kwargs):
            query = original(*args, **kwargs)
            alive.append(weakref.ref(query["features"]))
            self.assertLessEqual(sum(ref() is not None for ref in alive), 2)
            return query

        def patched(sink):
            values = runtime("dev")
            return patch.object(stages, "runtime", lambda layout: (*values[:2], fit(sink), *values[3:]))

        with TemporaryDirectory() as folder, patch.object(provider, "query", track), patched(fitted):
            streamed = stages.RecommendationStages(Path(folder) / "new", provider, repeats=20)
            version = streamed.train(ctx, selected, "candidate-relation")
        training, validation, split = provider.fit_queries(ctx, selected)
        rows = [("training", i, q) for i, q in enumerate(training)]
        rows += [("validation", i, q) for i, q in enumerate(validation)]
        with TemporaryDirectory() as folder, patched(expected), \
                patch.object(provider, "stream_fit_queries", return_value=(split, rows)):
            buffered = stages.RecommendationStages(Path(folder) / "old", provider, repeats=20)
            self.assertEqual(buffered.train(ctx, selected, "candidate-relation"), version)
        self.assertEqual(fitted, expected)

    def test_fit_rows_restore_export_order_and_keep_only_fitted_fields(self):
        provider, ctx, rows = self.rows()
        rows.reverse()
        train, valid, _ = provider._fit_queries(ctx, rows, preflight=False)
        expected = reconstruct_many(train + valid, "dev")
        parts = reconstruct_fit_rows(provider._stream_fit_queries(ctx, rows, preflight=False), "dev")
        self.assertEqual([len(part) for part in parts], [len(train), len(valid)])
        actual = [*parts[0], *parts[1]]
        self.assertEqual([q["request_id"] for q in actual], [q["request_id"] for q in expected])
        old, new = sha256(), sha256()
        for left, right in zip(expected, actual):
            self.assertLessEqual(right.keys(), set(FIT_FIELDS))
            stages.update_query_digest(old, left)
            stages.update_query_digest(new, right)
        self.assertEqual(new.digest(), old.digest())

    def rows(self):
        provider = self.case.inputs
        ctx = self.case.context
        rows = provider.requests()
        return provider, ctx, rows

    def test_replay_order_does_not_reorder_fit_or_its_digest(self):
        provider, ctx, rows = self.rows()
        rows.reverse()
        train, valid, _ = provider._fit_queries(ctx, rows, preflight=False)
        for stage, part in (("training", train), ("validation", valid)):
            self.assertEqual([q["request_id"] for q in part],
                             [r["request_id"] for r in rows if r["split"] == stage])
        rebuilt = reconstruct_many(train + valid, "dev")
        schema = train[0]["feature_names"], train[0]["price_policy"], set(self.case.sample)
        digest, reference = sha256(), sha256()
        expected = stages.checked_fit_timing(rebuilt[:len(train)], rebuilt[len(train):],
                                             *self.window, *schema, input_hash=digest)
        for query in rebuilt:
            stages.update_query_digest(reference, query)
            event = stages.rankable_event_time(query)
            if event is not None:
                reference.update(event.isoformat().encode() + b"\n")
        self.assertEqual(digest.digest(), reference.digest())
        queries = provider._stream_fit_queries(ctx, rows, preflight=False)
        self.assertEqual(stages.checked_stream_timing(queries, self.window, schema), expected)

    def test_export_position_breaks_ties_in_the_last_rankable_event(self):
        provider, ctx, rows = self.rows()
        training, validation, _ = provider._fit_queries(ctx, rows, preflight=False)
        query = training[-1]
        schema = query["feature_names"], query["price_policy"], set(self.case.sample)
        first = dict(query, request_id="first-in-export")
        stream = iter([("validation", 2, validation[-1]), ("training", 1, query), ("training", 0, first)])
        result = stages.checked_stream_timing(stream, self.window, schema)
        self.assertEqual(result["training"]["last_raw_event_request_id"], "first-in-export")

    def test_stream_rejects_cross_split_duplicates_late_truth_and_missing_groups(self):
        provider, ctx, rows = self.rows()
        training, validation, _ = provider._fit_queries(ctx, rows, preflight=False)
        t, v = training[-1], validation[-1]
        schema = t["feature_names"], t["price_policy"], set(self.case.sample)
        for bad in (dict(v, request_id=t["request_id"]), dict(v, truth_final_at=self.window[1]),
                    dict(v, truth=set()), dict(v, truth=set(v["items"]))):
            with self.subTest(request=bad["request_id"]), self.assertRaises(ValueError):
                stages.checked_stream_timing(iter([("training", 0, t), ("validation", 1, bad)]),
                                             self.window, schema)
        with self.assertRaises(ValueError):
            stages.checked_stream_timing(iter([("training", 0, t)]), self.window, schema)

    def test_last_request_still_runs_the_artifact_recheck(self):
        provider, ctx, rows = self.rows()
        queries = provider._stream_fit_queries(ctx, rows, preflight=False)
        next(queries)
        with (self.case.root / "requests.jsonl").open("ab") as stream:
            stream.write(b"\n")
        with self.assertRaisesRegex(ValueError, "checksum differs"):
            list(queries)
