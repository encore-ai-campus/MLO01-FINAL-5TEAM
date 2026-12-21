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

    def test_one_prior_per_exported_pair_and_two_independent_reconstructions(self):
        from ml.rec_model.price_inputs import team_training
        from ml.rec_model import inference
        original = self.case.inputs.records
        read = []

        def observed(artifact):
            for row in original(artifact):
                if artifact == self.case.spec['requests']:
                    read.append(row['request_id'])
                yield row

        with patch.object(self.case.inputs, 'records', side_effect=observed), \
                patch.object(team_training, 'reconstruct_prior_interest',
                             wraps=team_training.reconstruct_prior_interest) as prior, \
                patch.object(inference, 'request_team_candidates', wraps=inference.request_team_candidates) as build:
            rows = replay.reconstruct_pairs(self.pairs(), 'dev')
            for index, (left, right) in enumerate(rows, 1):
                self.assertEqual(read[-1], left['request_id'])
                self.assertEqual(left['request_id'], right['request_id'])
                self.assertEqual(prior.call_count, 3 * index)
                self.assertEqual(build.call_count, 4 * index)
                self.assertIsNot(left['features'], right['features'])
            self.assertEqual(prior.call_count, 12)
            self.assertEqual(read, [r['request_id'] for r in self.case.requests])

    def test_late_invalid_non_evaluation_rows_prevent_publication(self):
        case = self.case
        original = case.requests[0]
        for row, message in ((original, 'Duplicate'),
                             (dict(original, request_id='last', browser_purchase_ids=['2', '2']), 'distinct'),
                             (dict(original, request_id='last', split='invalid'), 'split')):
            with self.subTest(message=message):
                case.save_rows('requests.jsonl', case.requests + [row])
                case.inputs = case.refresh()
                rows = self.pairs()
                next(rows)
                with self.assertRaisesRegex(ValueError, message):
                    list(rows)
                with self.assertRaisesRegex(ValueError, message):
                    case.inputs.requests()

    def test_damaged_tail_after_scoring_leaves_no_comparison(self):
        case = self.case
        stage, candidate, _ = case.train()
        original = case.inputs.records

        def duplicate_tail(artifact):
            yield from original(artifact)
            if artifact == case.spec['requests']:
                yield case.requests[0]

        with patch.object(case.inputs, 'records', side_effect=duplicate_tail), \
                self.assertRaisesRegex(ValueError, 'Duplicate'):
            stage.compare(case.context, candidate)
        self.assertFalse((stage.directory / 'evaluation').exists())
        self.assertEqual(stage.compare(case.context, candidate)['bundle']['ndcg']['requests'], 4)

    def test_prior_is_scoped_to_a_pair_and_never_shared_after_error(self):
        from ml.rec_model.price_inputs import team_training
        case = self.case
        first = next(row for row in case.requests if row['split'] == 'evaluation')
        history = case.inputs.history(case.context)
        state = replay.RequestReplay(history, case.fixture.cfg)
        prefix = history.prefix(first['visible_event_count'])
        at = prefix[-1][0].ts

        def prepare(clock, batches=()):
            return state.prepare(prefix, first['event_id'], {}, browser_purchases=(),
                                 interest_batches=batches, feature_read_at=clock)[0]

        with patch.object(team_training, 'reconstruct_prior_interest',
                          wraps=team_training.reconstruct_prior_interest) as prior:
            with self.assertRaisesRegex(ValueError, 'future'), state.evaluation_pair():
                one = prepare(at)
                self.assertIs(one, prepare(at))
                with self.assertRaises(TypeError):
                    one.items[100] = None
                self.assertIsNot(one, prepare(at + 1))
                midnight = at - at % 86400
                self.assertIsNot(one, prepare(at, [team_training.InterestBatch(midnight, at + .1)]))
                self.assertEqual(prior.call_count, 3)
                prepare(at - 1)
            self.assertIsNot(one, prepare(at))
            with state.evaluation_pair():
                self.assertIsNot(one, prepare(at))
            self.assertEqual(prior.call_count, 5)

    def test_equal_numeric_values_cannot_hide_invalid_interest_batch_types(self):
        from ml.rec_model.price_inputs.team_training import InterestBatch
        case = self.case
        row = case.requests[-1]
        history = case.inputs.history(case.context)
        state = replay.RequestReplay(history, case.fixture.cfg)
        prefix = history.prefix(row['visible_event_count'])
        at = prefix[-1][0].ts
        midnight = at - at % 86400
        with state.evaluation_pair():
            state.prepare(prefix, row['event_id'], {}, browser_purchases=(), feature_read_at=at,
                          interest_batches=[InterestBatch(midnight, at)])
            with self.assertRaisesRegex(ValueError, 'Invalid interest batch'):
                state.prepare(prefix, row['event_id'], {}, browser_purchases=(), feature_read_at=at,
                              interest_batches=[InterestBatch(float(midnight), at)])

    def legacy_pairs(self, versions=('historical', 'historical')):
        source = self.case.inputs
        events = source.history(self.case.context)
        state = replay.RequestReplay(events, source.spec['publication']['policy'])
        rows = [r for r in source.requests() if r['split'] == 'evaluation']
        return source.ordered_queries(rows, events, self.case.context, state, versions=versions)

    def test_prior_interest_does_not_mix_different_relations_or_feature_matrices(self):
        case = self.case
        earlier = case.event('earlier', 53, 30, 'view', case.fixture.cutoff - 60)
        earlier.update(session_id='previous-53', raw_session_id='earlier-53')
        first = next(row for row in case.requests if row['split'] == 'evaluation')
        case.events.insert(first['visible_event_count'] - 1, earlier)
        for index, event in enumerate(case.events):
            event['source_row'] = index
        for row in case.requests:
            if row['split'] == 'evaluation':
                row['visible_event_count'] += 1
        case.save_rows('events.jsonl', case.events)
        case.save_rows('requests.jsonl', case.requests)
        fixtures.write_json(case.root / 'alternative.json', {'10': [[40, .99], [20, .1]]})
        case.spec['relations']['alternative'] = dict(case.spec['relations']['historical'],
                                                      neighbors=case.artifact('alternative.json'))
        case.inputs = case.refresh()
        versions = ('historical', 'alternative')
        history = case.inputs.history(case.context)
        prefix = history.prefix(first['visible_event_count'])
        prior, _ = replay.RequestReplay(history, case.fixture.cfg).prepare(
            prefix, first['event_id'], {}, browser_purchases=(), interest_batches=(),
            feature_read_at=prefix[-1][0].ts)
        self.assertIn(30, prior.items)
        previous = self.legacy_pairs(versions)
        flat = replay.reconstruct_many([item for pair in previous for item in pair], 'dev')
        expected = zip(flat[::2], flat[1::2], strict=True)
        paths = case.inputs.evaluation_queries(case.context, *versions)
        actual = list(replay.reconstruct_pairs(paths, 'dev'))
        self.assertEqual(len(actual), 4)
        self.assertTrue(any(a['items'] != b['items'] for a, b in actual))
        for pair, reference in zip(actual, expected, strict=True):
            self.assertNotEqual(pair[0]['team_input_sha256'], pair[1]['team_input_sha256'])
            for a, b in zip(pair, reference, strict=True):
                for name in ('request_id', 'items', 'sources', 'truth', 'team_input_sha256'):
                    self.assertEqual(a[name], b[name])
                np.testing.assert_array_equal(a['features'], b['features'])
                np.testing.assert_array_equal(a['extra_features'], b['extra_features'])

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
