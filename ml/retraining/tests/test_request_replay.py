"""Compare incremental requests with the existing complete-prefix reconstruction."""

from dataclasses import asdict, FrozenInstanceError
from hashlib import sha256
import unittest
from unittest.mock import patch

import numpy as np

from reco.core import DAY, FEATURES, Event, timestamp
from reco.team_replay import load_policy
from ml.rec_model.data_prep.team_sessions import iter_team_events
from ml.rec_model.hybrid_replay import attach_context
from ml.rec_model.price_inputs.team_training import InterestBatch, prepare_team_training_request
from ml.rec_model.price_policy import PriceState
from ml.retraining.request_replay import EventHistory, EventPrefix, RequestReplay, canonical, reconstruct_many


MIDNIGHT = timestamp('2019-11-02T00:00:00Z')


def row(name, ts, item, action, session, *, user=1, price=10.):
    return Event(name, ts, 0, 'fixture', user, item, action, 'category', 'brand', price, 'raw'), session


def history(rows):
    events = list(iter_team_events(rows))
    return EventHistory((event, event.session) for event in events)


def reference(prefix, event_id, config, neighbors, *, browser_purchases=(), interest_batches=(),
              feature_read_at=None):
    """Keep the old public path as an independent oracle, including hybrid context."""
    rows = list(prefix)
    prior, query = prepare_team_training_request(rows, event_id, config, neighbors,
        browser_purchases=browser_purchases, interest_batches=interest_batches,
        feature_read_at=feature_read_at)
    state, anchor = PriceState(config), None
    for event in iter_team_events(rows):
        if feature_read_at is not None and event.ts > feature_read_at:
            break
        state.observe(event)
        if event.event_id == event_id:
            anchor = event
            if feature_read_at is None:
                break
    attach_context(state, anchor, query)
    return prior, query


class RequestReplayTests(unittest.TestCase):
    def setUp(self):
        self.config = load_policy()

    def test_shared_event_snapshot_cannot_change_after_prefix_hashing(self):
        original = list(iter_team_events([row('a', MIDNIGHT, 10, 0, 's')]))
        snapshot = EventHistory((event, event.session) for event in original)
        digest = snapshot.digest(1)
        original[0].source = 'changed-original'
        self.assertEqual(snapshot.rows[0][0].source, 'fixture')
        self.assertEqual(snapshot.digest(1), digest)
        with self.assertRaises(FrozenInstanceError):
            snapshot.rows[0][0].source = 'changed-shared'

    def test_shared_history_rejects_time_reversal_before_replay(self):
        events = list(iter_team_events([row('a', MIDNIGHT, 10, 0, 's'),
                                       row('b', MIDNIGHT + 1, 11, 0, 's')]))
        events[1].ts = MIDNIGHT - 1
        with self.assertRaisesRegex(ValueError, 'event-time order'):
            EventHistory((event, event.session) for event in events)

    def compare(self, replay, prefix, event_id, neighbors=None, *, browser_purchases=(),
                interest_batches=(), feature_read_at=None):
        neighbors = {} if neighbors is None else neighbors
        kwargs = dict(browser_purchases=browser_purchases, interest_batches=interest_batches,
                      feature_read_at=feature_read_at)
        expected_prior, expected = reference(prefix, event_id, self.config, neighbors, **kwargs)
        actual_prior, actual = replay.prepare(prefix, event_id, neighbors, **kwargs)
        self.assertEqual(actual_prior, expected_prior)
        for key in ('items', 'sources', 'excluded', 'cf_scores', 'popular', 'evidence'):
            self.assertEqual(actual[key], expected[key], key)
        for key, width in (('features', 18), ('extra_features', 4)):
            self.assertEqual(actual[key].shape, (len(actual['items']), width))
            self.assertEqual(actual[key].dtype, np.float32)
            np.testing.assert_array_equal(actual[key], expected[key], err_msg=key)
        return actual_prior, actual

    def test_prefixes_share_backing_and_preserve_exact_index_and_slice_boundaries(self):
        source = history([row(str(i), MIDNIGHT + i, i, 0, 'S') for i in range(6)])
        prefixes = [source.prefix(i) for i in range(1, 7)]
        self.assertTrue(all(prefix.history is source for prefix in prefixes))
        self.assertIs(prefixes[1][-1], source.rows[1])
        self.assertIs(prefixes[5][:3].history, source)
        self.assertEqual(list(prefixes[5][:3]), list(source.rows[:3]))
        self.assertEqual(prefixes[5][1:5:2], [source.rows[1], source.rows[3]])
        self.assertEqual(prefixes[0][:0], [])
        with self.assertRaises(IndexError):
            _ = prefixes[0][1]
        for count in (0, -1, 7, True, 1.5):
            with self.subTest(count=count), self.assertRaises(ValueError):
                source.prefix(count)

    def test_incremental_digest_binds_every_row_once_in_increasing_prefix_order(self):
        source = history([row(str(i), MIDNIGHT + i, i, 0, 'S') for i in range(12)])
        expected = sha256()
        with patch('ml.retraining.request_replay.canonical', wraps=canonical) as encode:
            for count in range(1, 13):
                event, session = source.rows[count - 1]
                expected.update(canonical([asdict(event), session]) + b'\n')
                self.assertEqual(source.digest(count), expected.hexdigest())
                self.assertEqual(source.digest(count), expected.hexdigest())
            self.assertEqual(encode.call_count, len(source.rows))
        self.assertNotEqual(source.digest(11), source.digest(12))

    def test_sequential_requests_match_full_replay_with_only_one_observation_per_event(self):
        rows = [row(f'event:{i}', MIDNIGHT + i, 100 + i % 7, i % 3,
                    f'S-{i % 4}', user=i % 4 + 1, price=0. if i % 5 == 0 else 10. + i)
                for i in range(40)]
        source = history(rows)
        replay = RequestReplay(source, self.config)
        neighbors = {item: [(100 + (item + 1) % 7, .5)] for item in range(100, 107)}
        for count in range(1, 41):
            with self.subTest(count=count):
                event = source.rows[count - 1][0]
                self.compare(replay, source.prefix(count), event.event_id, neighbors,
                             feature_read_at=event.ts)
        self.assertEqual(replay.observed_events, len(source.rows))

    def test_anonymous_current_purchases_and_other_browser_purchases_stay_separate(self):
        for user in (None, 1):
            with self.subTest(user=user):
                source = history([
                    row('web:other-purchase', MIDNIGHT, 107, 2, 'B', user=None),
                    row('web:view', MIDNIGHT + 1, 102, 0, 'A', user=user),
                    row('web:cart1', MIDNIGHT + 2, 101, 1, 'A', user=user),
                    row('web:cart2', MIDNIGHT + 3, 103, 1, 'A', user=user),
                    row('web:buy1', MIDNIGHT + 4, 101, 2, 'A', user=user),
                    row('web:buy2', MIDNIGHT + 5, 103, 2, 'A', user=user),
                ])
                replay = RequestReplay(source, self.config)
                prior, query = self.compare(replay, source.prefix(6), 'web:buy2',
                    {102: [(101, .9), (103, .8), (107, .7)]}, feature_read_at=MIDNIGHT + 65)
                self.assertTrue({101, 103}.issubset(query['excluded']))
                self.assertNotIn(107, query['excluded'])
                if user is None:
                    self.assertFalse(prior.items)

    def test_login_retains_anonymous_current_events_and_strict_purchase_cutoff(self):
        self.config = {**self.config, 'purchase_exclusion_days': 1}
        read_at = MIDNIGHT + 60
        source = history([
            row('web:boundary-buy', read_at - DAY, 107, 2, 'old', user=1),
            row('web:inside-buy', read_at - DAY + 1, 105, 2, 'old', user=1),
            row('web:anonymous-view', MIDNIGHT - 60, 104, 0, 'A', user=None, price=0.),
            row('web:other-browser', MIDNIGHT + 4, 106, 1, 'B', user=None),
            row('web:logged-in', read_at, 103, 1, 'A', user=1),
        ])
        replay = RequestReplay(source, self.config)
        _, query = self.compare(replay, source.prefix(5), 'web:logged-in',
            {104: [(105, .9), (107, .8)]}, browser_purchases={106}, feature_read_at=read_at)
        self.assertEqual(query['excluded'], {105, 106})
        self.assertIn('session_interest', query['sources'][104])
        self.assertIn('cf', query['sources'][107])

    def test_two_browsers_across_midnight_preserve_current_and_prior_contributions(self):
        source = history([
            row('web:B-cart', MIDNIGHT - 600, 102, 1, 'B'),
            row('web:A-view', MIDNIGHT - 300, 101, 0, 'A', price=0.),
            row('web:B-view1', MIDNIGHT + 60, 103, 0, 'B'),
            row('web:B-view2', MIDNIGHT + 120, 103, 0, 'B'),
            row('web:A-request', MIDNIGHT + 300, 104, 1, 'A'),
        ])
        replay = RequestReplay(source, self.config)
        prior, query = self.compare(replay, source.prefix(5), 'web:A-request',
            interest_batches=(InterestBatch(MIDNIGHT, MIDNIGHT),), feature_read_at=MIDNIGHT + 300)
        self.assertEqual(set(prior.items), {102, 103})
        self.assertEqual(prior.items[103].view_count, 2)
        self.assertEqual(query['sources'][101], ['session_interest'])
        self.assertEqual(query['features'][query['items'].index(101), FEATURES.index('price_missing')], 1.)

    def test_same_clock_exact_prefix_exposes_only_visible_cart_and_purchase(self):
        source = history([
            row('web:B-cart', MIDNIGHT, 102, 1, 'B'),
            row('web:A-anchor', MIDNIGHT, 104, 1, 'A'),
            row('web:B-newcart', MIDNIGHT, 103, 1, 'B'),
            row('web:B-purchase', MIDNIGHT, 102, 2, 'B'),
        ])
        replay = RequestReplay(source, self.config)
        for count in (2, 3, 4):
            with self.subTest(count=count):
                prior, query = self.compare(replay, source.prefix(count), 'web:A-anchor',
                                           feature_read_at=MIDNIGHT)
                self.assertEqual(103 in prior.items, count >= 3)
                self.assertEqual(102 in query['excluded'], count == 4)
                self.assertEqual(102 in query['items'], count < 4)
        self.assertEqual(replay.observed_events, 4)

    def test_delayed_batch_publication_changes_prior_at_strict_boundary_without_reobserving(self):
        source = history([
            *[row(f'view:{i}', MIDNIGHT - 100 + i, 100 + i, 0, 'B') for i in range(25)],
            row('web:anchor', MIDNIGHT + 300, 900, 1, 'A'),
        ])
        replay = RequestReplay(source, self.config)
        batches = (InterestBatch(MIDNIGHT, MIDNIGHT + 300.125),
                   InterestBatch(MIDNIGHT - DAY, MIDNIGHT - DAY + 60))
        for read_at, expected in ((MIDNIGHT + 300, 25), (MIDNIGHT + 300.125, 25),
                                  (MIDNIGHT + 300.126, 20)):
            with self.subTest(read_at=read_at):
                prior, _ = self.compare(replay, source.prefix(26), 'web:anchor',
                    interest_batches=batches, feature_read_at=read_at)
                self.assertEqual(set(prior.items), set(range(125 - expected, 125)))
        self.assertEqual(replay.observed_events, 26)

    def test_yesterday_limit_precedes_session_removal_and_today_can_add_thirty_first_item(self):
        rows = [row(f'catalog:{item}', MIDNIGHT - 8 * DAY, item, 0, 'catalog', user=2)
                for item in range(1, 106)]
        rows += [row('Q:cart', MIDNIGHT - 4000, 2001, 1, 'B'),
                 row('P:other', MIDNIGHT - 3700, 2000, 0, 'B'),
                 row('P:current', MIDNIGHT - 800, 2000, 0, 'A')]
        rows += [row(f'cart:{i}', MIDNIGHT - 790 + i, 1101 + i, 1, 'B') for i in range(9)]
        rows += [row(f'view:{i}', MIDNIGHT - 700 + i, 1001 + i, 0, 'B') for i in range(20)]
        rows += [row('C:today', MIDNIGHT + 100, 2002, 1, 'C'),
                 row('web:request', MIDNIGHT + 300, 9200, 1, 'A')]
        source = history(rows)
        replay = RequestReplay(source, self.config)
        prior, query = self.compare(replay, source.prefix(len(rows)), 'web:request',
            interest_batches=(InterestBatch(MIDNIGHT, MIDNIGHT),), feature_read_at=MIDNIGHT + 300)
        self.assertEqual(len(prior.items), 31)
        self.assertNotIn(2001, prior.items)
        self.assertEqual(prior.items[2000].view_count, 1)
        self.assertEqual(query['sources'][2000], ['session_interest'])
        self.assertEqual(query['sources'][2002], ['prior_visit_interest'])

    def test_invalid_stale_anchor_and_future_prefix_are_rejected(self):
        source = history([row('web:first', MIDNIGHT, 101, 0, 'A'),
                          row('web:last', MIDNIGHT, 102, 1, 'A'),
                          row('web:future', MIDNIGHT + 1, 103, 1, 'B')])
        replay = RequestReplay(source, self.config)
        kwargs = dict(browser_purchases=(), interest_batches=(), feature_read_at=MIDNIGHT)
        for call in (lambda: reference(source.prefix(2), 'web:first', self.config, {}, **kwargs),
                     lambda: replay.prepare(source.prefix(2), 'web:first', {}, **kwargs)):
            with self.assertRaisesRegex(ValueError, 'end at this request'):
                call()
        with self.assertRaisesRegex(ValueError, 'future'):
            replay.prepare(source.prefix(3), 'web:last', {}, **kwargs)
        with self.assertRaisesRegex(ValueError, 'outside'):
            replay.prepare(source.prefix(1), 'web:last', {}, **kwargs)

    def test_action_mode_requires_prefix_to_end_at_anchor_and_decreasing_prefix_replays_exactly(self):
        source = history([row('web:first', MIDNIGHT, 101, 0, 'A'),
                          row('web:last', MIDNIGHT, 102, 1, 'A')])
        replay = RequestReplay(source, self.config)
        self.compare(replay, source.prefix(2), 'web:last')
        self.compare(replay, source.prefix(1), 'web:first')
        self.assertEqual(replay.observed_events, 3)
        with self.assertRaises(ValueError):
            replay.prepare(source.prefix(2), 'web:first', {}, browser_purchases=(),
                           interest_batches=(), feature_read_at=None)

    def test_reconstruction_restores_original_request_order_and_observes_each_event_once(self):
        source = history([row(f'web:{i}', MIDNIGHT + i, 101 + i, 1, 'A') for i in range(8)])
        queries = []
        for count in (8, 2, 5, 3):
            prefix, event = source.prefix(count), source.rows[count - 1][0]
            prior, query = reference(prefix, event.event_id, self.config, {}, feature_read_at=event.ts)
            query.update(request_id=f'request-{count}', event_id=event.event_id, user=event.user,
                         session_id=event.session, as_of=prior.as_of,
                         team_input={'rows': prefix, 'config': self.config, 'neighbors': {},
                                     'browser_purchases': (), 'interest_batches': (),
                                     'feature_read_at': event.ts})
            queries.append(query)
        replays = []

        class RecordedReplay(RequestReplay):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                replays.append(self)

        with patch('ml.retraining.request_replay.RequestReplay', RecordedReplay):
            checked = reconstruct_many(queries, 'dev')
        self.assertEqual([q['request_id'] for q in checked], [q['request_id'] for q in queries])
        self.assertEqual(len(replays), 1)
        self.assertEqual(replays[0].observed_events, 8)
        for old, new in zip(queries, checked):
            self.assertEqual(old['items'], new['items'])
            self.assertEqual(old['sources'], new['sources'])
            np.testing.assert_array_equal(old['features'], new['features'])
            np.testing.assert_array_equal(old['extra_features'], new['extra_features'])
            self.assertEqual(len(new['team_input_sha256']), 64)
        queries[0]['features'][0, 0] += 1
        with self.assertRaisesRegex(ValueError, 'differ'):
            reconstruct_many(queries, 'dev')


if __name__ == '__main__':
    unittest.main()
