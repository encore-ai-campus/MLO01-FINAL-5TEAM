"""Evaluation parity, bounded retention and saved-ranker reuse; no team execution."""

import gc
import shutil
import unittest
from unittest.mock import patch

import numpy as np

from ml.retraining import request_replay as replay
from ml.retraining.recommendation_stages import RecommendationStages, file_sha
from ml.retraining.tests import test_recommendation_inputs as fixtures


class StreamingEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.FrozenInputTests('runTest')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def pairs(self):
        return self.case.inputs.evaluation_queries(self.case.context, 'historical', 'historical')

    def legacy_pairs(self):
        source = self.case.inputs
        events = source.history(self.case.context)
        state = replay.RequestReplay(events, source.spec['publication']['policy'])
        rows = [r for r in source.requests() if r['split'] == 'evaluation']
        return source.ordered_queries(rows, events, self.case.context, state,
                                      versions=('historical', 'historical'))

    def test_adapter_builds_only_the_requested_pair_and_checks_files_on_completion(self):
        with patch.object(self.case.inputs, 'query', wraps=self.case.inputs.query) as query:
            pairs = self.pairs()
            self.assertEqual(query.call_count, 0)
            next(pairs)
            self.assertEqual(query.call_count, 2)
            next(pairs)
            self.assertEqual(query.call_count, 4)
            path = self.case.root / 'events.jsonl'
            path.write_bytes(path.read_bytes() + b' ')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                list(pairs)

    def test_streaming_matches_sorted_reconstruction_including_reversed_exports(self):
        for reverse in (False, True):
            if reverse:
                self.case.requests.reverse()
                self.case.save_rows('requests.jsonl', self.case.requests)
                self.case.inputs = self.case.refresh()
            old = self.legacy_pairs()
            flat = replay.reconstruct_many([q for pair in old for q in pair], 'dev')
            expected = list(zip(flat[::2], flat[1::2]))
            actual = list(replay.reconstruct_pairs(self.pairs(), 'dev'))
            self.assertEqual(len(actual), len(expected))
            for left, right in zip(actual, expected, strict=True):
                for a, b in zip(left, right, strict=True):
                    for name in ('request_id', 'items', 'sources', 'truth', 'team_input_sha256',
                                 'team_input_digest_version', 'as_of', 'session_id'):
                        self.assertEqual(a[name], b[name])
                    np.testing.assert_array_equal(a['features'], b['features'])
                    np.testing.assert_array_equal(a['extra_features'], b['extra_features'])

    def test_corrupt_features_and_invalid_pairs_still_fail(self):
        pairs = list(self.pairs())
        pairs[-1][1]['features'][0, 0] += 1
        with self.assertRaisesRegex(ValueError, 'differ'):
            list(replay.reconstruct_pairs(pairs, 'dev'))
        for bad in ((), (1,), (1, 2, 3), 'pair'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'evaluation pair'):
                list(replay.reconstruct_pairs([bad], 'dev'))

    def test_saved_ranker_and_all_four_ranked_files_match_materialized_reference(self):
        stage, candidate, _ = self.case.train()
        original = {name: file_sha(stage.directory / 'candidate' / name)
                    for name in ('ranker.txt', 'training.json')}
        other = self.case.root / 'materialized-reference'
        shutil.copytree(stage.directory / 'candidate', other / 'candidate')
        reference = RecommendationStages(other, self.case.inputs, repeats=20)

        def materialized(pairs, layout):
            flat = replay.reconstruct_many([q for pair in list(pairs) for q in pair], layout)
            yield from zip(flat[::2], flat[1::2])

        with patch('ml.rec_model.ranking_training.fit_ranker', side_effect=AssertionError('refit forbidden')):
            actual = stage.compare(self.case.context, candidate)
            with patch.object(replay, 'reconstruct_pairs', materialized):
                expected = reference.compare(self.case.context, candidate)
        self.assertEqual(actual, expected)
        for name in ('old_rules.jsonl', 'new_rules.jsonl', 'old_bundle.jsonl', 'new_bundle.jsonl',
                     'report.json', 'verification.json'):
            self.assertEqual((stage.directory / 'evaluation' / name).read_bytes(),
                             (other / 'evaluation' / name).read_bytes(), name)
        self.assertEqual(original, {name: file_sha(stage.directory / 'candidate' / name) for name in original})

    def test_retained_query_objects_do_not_grow_with_request_count(self):
        class Tracked(dict):
            live = peak = 0

            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                Tracked.live += 1
                Tracked.peak = max(Tracked.peak, Tracked.live)

            def __del__(self):
                Tracked.live -= 1

        def source(count):
            for i in range(count):
                yield Tracked(request_id=i), Tracked(request_id=i)

        with patch('ml.retraining.recommendation_stages.reconstructed_query',
                   new=lambda q, *_args, **_kwargs: Tracked(q)):
            for pair in replay.reconstruct_pairs(source(1000), 'dev'):
                self.assertEqual(pair[0]['request_id'], pair[1]['request_id'])
            del pair
            gc.collect()
            self.assertEqual(Tracked.live, 0)
            self.assertLess(Tracked.peak, 12)

    def test_compare_scores_before_fetching_the_next_pair_and_rejects_old_pattern(self):
        stage, candidate, _ = self.case.train()
        original = self.case.inputs.evaluation_queries
        from ml.rec_model.hybrid_replay import score_hybrid
        with patch('ml.rec_model.hybrid_replay.score_hybrid', wraps=score_hybrid) as score:
            def guarded(*args):
                for index, pair in enumerate(original(*args)):
                    if index:
                        self.assertGreaterEqual(score.call_count, index,
                                                'provider was exhausted before scoring')
                    yield pair

            def materialized(pairs, layout):
                flat = replay.reconstruct_many([q for pair in list(pairs) for q in pair], layout)
                yield from zip(flat[::2], flat[1::2])

            with patch.object(self.case.inputs, 'evaluation_queries', guarded):
                with patch.object(replay, 'reconstruct_pairs', materialized):
                    with self.assertRaisesRegex(AssertionError, 'exhausted before scoring'):
                        stage.compare(self.case.context, candidate)
                self.assertFalse((stage.directory / 'evaluation').exists())
                report = stage.compare(self.case.context, candidate)
            self.assertEqual(report['bundle']['ndcg']['requests'], 4)


if __name__ == '__main__':
    unittest.main()
