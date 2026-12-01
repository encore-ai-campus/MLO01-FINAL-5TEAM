import unittest
from math import log1p

import numpy as np

from ml.rec_model.candidates.team_prior_interest import PriorSessionItem, TeamPriorInterest
from reco.core import DAY, FEATURES, Event, timestamp
from ml.rec_model.data_prep.team_sessions import iter_team_events, prepare_team_sessions
from ml.rec_model.inference import rank_team_request, request_team_candidates
from ml.rec_model.price_policy import PriceState
from ml.rec_model.price_inputs.team_training import InterestBatch, prepare_team_training_request
from reco.team_replay import load_policy


MIDNIGHT = timestamp('2019-11-02T00:00:00Z')
REQUEST_TIME = MIDNIGHT + 300
VISIBLE_BATCHES = (InterestBatch(MIDNIGHT, MIDNIGHT),)


def fixture_event(event_id, ts, item, action, session, *, user=1, price=10.):
    return Event(event_id, ts, 0, 'fixture', user, item, action, 'fixture', 'fixture', price, 'raw'), session


class TeamTrainingParityTest(unittest.TestCase):

    def test_home_after_purchase_excludes_bought_item_in_reconstruction_and_serving(self):
        class Relations(dict):
            version = 'test-relations'

        config = load_policy()
        bought, other = 101, 102
        relations = Relations({other: [(bought, .9)]})
        for user in (None, 1):
            rows = [
                fixture_event('web:view', MIDNIGHT, other, 0, 'S', user=user),
                fixture_event('web:cart', MIDNIGHT + 1, bought, 1, 'S', user=user),
                fixture_event('web:purchase', MIDNIGHT + 2, bought, 2, 'S', user=user),
            ]
            state = PriceState(config)
            events = list(iter_team_events(rows))
            for event in events[:-1]:
                state.observe(event)
            cart, purchase = events[-2:]
            before = rank_team_request(state, cart, relations, rec_model_version='test-bundle',
                prior_interest=TeamPriorInterest(cart.event_id, user, 'S', cart.ts, {}),
                current_events=events[:-1], user_purchases=(), browser_purchases=())
            self.assertEqual(before['items'][0]['item_id'], bought)
            state.observe(purchase)
            for read_at in (purchase.ts, purchase.ts + 60):
                with self.subTest(user=user, read_at=read_at):
                    _, offline = prepare_team_training_request(rows, purchase.event_id, config, relations,
                        interest_batches=(), browser_purchases=(), feature_read_at=read_at)
                    # Both purchase lists may still be empty at the first home read.
                    inputs = dict(prior_interest=TeamPriorInterest(purchase.event_id, user, 'S', read_at, {}),
                                  current_events=events, user_purchases=(), browser_purchases=(),
                                  feature_read_at=read_at)
                    online = request_team_candidates(state, purchase, relations, tuple(config['request_weights']),
                                                     **inputs)
                    for query in (offline, online):
                        self.assertIn(bought, query['excluded'])
                        self.assertEqual(query['items'], [other])
                    self.assertEqual(online['sources'], offline['sources'])
                    self.assertEqual(online['features'].shape, (1, 18))
                    np.testing.assert_array_equal(online['features'], offline['features'])
                    home = rank_team_request(state, purchase, relations, rec_model_version='test-bundle', **inputs)
                    self.assertEqual([item['item_id'] for item in home['items']], [other])

    def test_home_after_two_purchases_before_purchase_history_refresh(self):
        class Relations(dict):
            version = 'test-relations'

        config = load_policy()
        first, last, other = 101, 103, 102
        relations = Relations({other: [(first, .9), (last, .8)]})
        actions = [(other, 0), (first, 1), (last, 1), (first, 2), (last, 2)]
        for user in (1, None):
            with self.subTest(user=user):
                rows = [fixture_event(f'web:{i}', MIDNIGHT + i, item, action, 'S', user=user)
                        for i, (item, action) in enumerate(actions)]
                events = list(iter_team_events(rows))
                purchase = events[-1]
                state = PriceState(config)
                for event in events:
                    state.observe(event)

                _, offline = prepare_team_training_request(
                    rows, purchase.event_id, config, relations, interest_batches=(),
                    browser_purchases=(), feature_read_at=purchase.ts)
                inputs = dict(prior_interest=TeamPriorInterest(purchase.event_id, user, 'S', purchase.ts, {}),
                              current_events=events, user_purchases=(), browser_purchases=(),
                              feature_read_at=purchase.ts)
                online = request_team_candidates(state, purchase, relations, tuple(config['request_weights']),
                                                 **inputs)
                self.assertEqual((offline['items'], online['items']), ([other], [other]))
                for query in (offline, online):
                    self.assertTrue({first, last}.issubset(query['excluded']))
                self.assertEqual(offline['sources'], online['sources'])
                self.assertEqual(online['features'].shape, (1, 18))
                np.testing.assert_array_equal(offline['features'], online['features'])
                home = rank_team_request(state, purchase, relations, rec_model_version='test-bundle', **inputs)
                self.assertEqual([item['item_id'] for item in home['items']], [other])

    def test_purchase_without_home_read_does_not_trigger_recommendations(self):
        rows = [fixture_event('web:purchase', MIDNIGHT, 101, 2, 'S')]
        config = load_policy()
        event, = iter_team_events(rows)
        state = PriceState(config)
        state.observe(event)
        with self.assertRaisesRegex(ValueError, 'home'):
            prepare_team_training_request(rows, event.event_id, config, {}, interest_batches=(), browser_purchases=())
        with self.assertRaisesRegex(ValueError, 'home'):
            request_team_candidates(state, event, {}, tuple(config['request_weights']),
                                    prior_interest=TeamPriorInterest(event.event_id, 1, 'S', event.ts, {}),
                                    current_events=[event], user_purchases=(), browser_purchases=())

    def test_replay_session_owner_collision_is_rejected_in_training_and_serving(self):
        first, target = '2019-Nov.csv.gz:0', '2019-Nov.csv.gz:1'
        rows = [fixture_event(first, MIDNIGHT, 101, 0, 'S', user=1),
                fixture_event(target, MIDNIGHT + 1, 102, 1, 'S', user=2)]
        config = load_policy()
        # A later collision must not invalidate an earlier point-in-time request.
        prepare_team_training_request(rows, first, config, {}, interest_batches=VISIBLE_BATCHES, browser_purchases=())
        with self.assertRaisesRegex(ValueError, 'more than one user'):
            prepare_team_training_request(rows, target, config, {}, interest_batches=VISIBLE_BATCHES, browser_purchases=())

        events = list(iter_team_events(rows))
        state = PriceState(config)
        for event in events:
            state.observe(event)
        prior = TeamPriorInterest(target, 2, 'S', MIDNIGHT + 1, {})
        with self.assertRaisesRegex(ValueError, 'more than one user'):
            request_team_candidates(state, events[-1], {}, tuple(config['request_weights']),
                                    prior_interest=prior, current_events=events,
                                    user_purchases=(), browser_purchases=())

    def test_browser_session_can_keep_its_id_after_login_changes(self):
        for prefix in ('web:', 'load:'):
            with self.subTest(prefix=prefix):
                rows = [fixture_event(prefix + 'a', MIDNIGHT, 101, 0, 'S', user=1),
                        fixture_event(prefix + 'b', MIDNIGHT + 1, 102, 1, 'S', user=2)]
                prior, query = prepare_team_training_request(rows, prefix + 'b', load_policy(), {},
                                                             interest_batches=VISIBLE_BATCHES, browser_purchases=())
                self.assertFalse(prior.items)
                self.assertIn('session_interest', query['sources'][101])

    def test_rejects_mislabeled_ranking_policy_before_candidate_lookup(self):
        class NoLookup:
            version = 'ready'

            def get_many(self, items):
                raise AssertionError('A mislabeled policy must be rejected before looking up candidates')

        rows = [fixture_event('web:r', MIDNIGHT, 101, 1, 'S')]
        event, = iter_team_events(rows)
        for mode, field, wrong_label in (
            ('rules', 'ranking_mode', 'protected_interest_then_lightgbm'),
            ('hybrid', 'demo_ranking_mode', 'cart_recent_purchase_popularity'),
        ):
            with self.subTest(mode=mode):
                state = PriceState({**load_policy(), field: wrong_label})
                state.observe(event)
                with self.assertRaisesRegex(ValueError, 'ranking mode'):
                    rank_team_request(state, event, NoLookup(), mode=mode, rec_model_version='bundle',
                                      booster=object(), ranker_version='ranker',
                                      prior_interest=TeamPriorInterest(event.event_id, 1, 'S', MIDNIGHT, {}),
                                      current_events=[event], user_purchases=(), browser_purchases=())

    def test_reason_priority_for_each_candidate_source(self):
        from ml.rec_model.inference import item_reason
        rules = [('session_interest', '이번 세션에서 관심을 보인 상품'),
                 ('prior_visit_interest', '이전 세션에서 관심을 보인 상품'),
                 ('cf', '최근 관심 상품과 함께 관심받은 상품'),
                 ('purchase_popular', '최근 구매 인기 상품'),
                 ('catalog_fallback', '추천 정보가 부족해 상품 목록에서 보충')]
        for i, (source, reason) in enumerate(rules):
            with self.subTest(source=source):
                self.assertEqual(item_reason([source]), reason)
                self.assertEqual(item_reason([s for s, _ in reversed(rules[i:])]), reason)
        with self.assertRaises(ValueError):
            item_reason(['unrecognized'])

    def test_team_modes_reorder_the_tail_and_report_actual_inputs(self):
        class Ranker:
            def predict(self, features, num_threads):
                self.last_shape = features.shape
                return np.arange(len(features))

        class Relations(dict):
            version = 'test-retriever'

        config = load_policy()
        rows = [fixture_event(f'catalog:{item}', MIDNIGHT - 1, item, 0, 'C', user=2) for item in range(1, 15)]
        rows.append(fixture_event('request', MIDNIGHT, 90, 1, 'A'))
        state = PriceState(config)
        for event in iter_team_events(rows):
            state.observe(event)
        args = dict(prior_interest=TeamPriorInterest('request', 1, 'A', MIDNIGHT, {}),
                    current_events=[event], user_purchases=(), browser_purchases=(), rec_model_version='test-bundle')
        relations = Relations({90: [(2, .6)]})
        model = Ranker()
        rules = rank_team_request(state, event, relations, **args)
        hybrid = rank_team_request(state, event, relations, mode='hybrid', booster=model, ranker_version='test-ranker', **args)
        self.assertEqual(model.last_shape, (15, 18))
        self.assertEqual(rules['items'][0], hybrid['items'][0])
        self.assertEqual(rules['items'][0]['item_id'], 90)
        self.assertNotEqual(rules['items'][1:], hybrid['items'][1:])
        self.assertEqual(rules['ranker_version'], None)
        self.assertEqual(hybrid['ranker_version'], 'test-ranker')
        self.assertEqual((hybrid['retriever_version'], hybrid['rec_model_version']), ('test-retriever', 'test-bundle'))
        self.assertEqual([i['rank'] for i in hybrid['items']], list(range(1, 11)))

    def test_anonymous_does_not_use_other_browsers_for_features_or_candidate_seeds(self):
        history = [
            fixture_event('web:a', MIDNIGHT, 104, 1, 'A', user=None),
            fixture_event('web:b', MIDNIGHT + 1, 103, 0, 'B', user=None),
            fixture_event('web:c', MIDNIGHT + 2, 102, 1, 'B', user=None),
        ]
        config = load_policy()
        prior, query = prepare_team_training_request(history, 'web:c', config, {104: [(103, .9)]},
                                                     interest_batches=VISIBLE_BATCHES, browser_purchases={103})
        self.assertEqual(dict(prior.items), {})
        self.assertEqual(query['excluded'], {103})
        self.assertFalse(query['features'][:, FEATURES.index('source_cf')].any())
        self.assertNotIn('prior_visit_interest', query['sources'].get(104, []))
        np.testing.assert_allclose(query['features'][:, FEATURES.index('history_size_log')], log1p(2))

    def test_login_keeps_anonymous_current_events_and_excludes_browser_and_user_purchases(self):
        history = [
            fixture_event('web:old', MIDNIGHT - 30 * DAY, 107, 2, 'prev-1', user='web-17'),
            fixture_event('web:purchase', MIDNIGHT - 600, 105, 2, 'prev-2', user='web-17'),
            fixture_event('web:view', MIDNIGHT - 60, 104, 0, 'A', user=None),
            fixture_event('web:other', MIDNIGHT + 4, 106, 1, 'B', user=None),
            fixture_event('web:request', MIDNIGHT + 60, 103, 1, 'A', user='web-17'),
        ]
        events, sessions = prepare_team_sessions(history)
        config = load_policy()
        relations = type('Relations', (dict,), {'version': 'fixture-rel'})({104: [(105, .8), (107, .6)]})
        prior, offline = prepare_team_training_request(history, 'web:request', config, relations,
            interest_batches=VISIBLE_BATCHES, browser_purchases={106})
        self.assertEqual(len(sessions['A']), 2)
        self.assertFalse(prior.items)
        self.assertEqual(offline['excluded'], {105, 106})
        self.assertIn('cf', offline['sources'][107])
        state = PriceState(config)
        for event in events:
            state.observe(event)
        supplied = dict(prior_interest=prior, current_events=sessions['A'], user_purchases=['105'], browser_purchases=['106'])
        request = events[-1]
        online = request_team_candidates(state, request, relations, tuple(config['request_weights']), **supplied)
        self.assertEqual(offline['sources'], online['sources'])
        np.testing.assert_array_equal(offline['features'], online['features'])
        result = rank_team_request(state, request, relations, rec_model_version='fixture-deploy', **supplied)
        self.assertEqual((result['rec_model_version'], result['retriever_version'], result['ranker_version']),
                         ('fixture-deploy', 'fixture-rel', None))
        self.assertEqual(result['items'][0]['item_id'], 103)
        self.assertEqual(result['items'][0]['reason'], '이번 세션에서 관심을 보인 상품')
        self.assertFalse({105, 106}.intersection(item['item_id'] for item in result['items']))
        with self.assertRaisesRegex(ValueError, 'loaded, versioned ranker'):
            rank_team_request(state, request, relations, mode='hybrid', rec_model_version='fixture', **supplied)
        wrong_session = {**supplied, 'current_events': [events[3], request]}
        with self.assertRaisesRegex(ValueError, 'Current session'):
            rank_team_request(state, request, relations, rec_model_version='fixture', **wrong_session)
        for invalid in ('106', ['wrong-id'], [True], None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                rank_team_request(state, request, relations, rec_model_version='fixture',
                                  **{**supplied, 'browser_purchases': invalid})

    def compare_request(self, history, expected_items, *, expected_current_count, after_request=()):
        config = {**load_policy(), 'direct_items': 2}
        fixture_relations = {9200: [(105, .4)]}
        catalog = [fixture_event(f'catalog:{item}', MIDNIGHT - 8 * DAY, item, 0, 'catalog', user=2)
                   for item in range(1, 106)]
        request_row = fixture_event('request', REQUEST_TIME, 9200, 1, 'A')
        prefix = [*catalog, *history, request_row]
        offline_interest, offline_query = prepare_team_training_request(
            [*prefix, *after_request], 'request', config, fixture_relations, interest_batches=VISIBLE_BATCHES, browser_purchases=()
        )

        online_state = PriceState(config)
        online_events = list(iter_team_events(prefix))
        for request in online_events:
            online_state.observe(request)
        fixture_response = TeamPriorInterest('request', 1, 'A', REQUEST_TIME, expected_items)
        online_query = request_team_candidates(online_state, request, fixture_relations,
                                               tuple(config['request_weights']), prior_interest=fixture_response,
                                               current_events=[e for e in online_events if e.session == 'A'],
                                               user_purchases=(), browser_purchases=())

        self.assertEqual(offline_interest, fixture_response)
        self.assertEqual(len(offline_query['items']), 100)
        self.assertEqual(offline_query['items'], online_query['items'])
        self.assertEqual(offline_query['sources'], online_query['sources'])
        self.assertEqual(offline_query['features'].shape, (100, 18))
        np.testing.assert_array_equal(offline_query['features'], online_query['features'])
        np.testing.assert_allclose(offline_query['features'][:, FEATURES.index('session_actions_log')],
                                   log1p(expected_current_count))
        return offline_query

    def test_interleaved_browsers_keep_current_visits_out_of_prior_aggregate(self):
        history = [
            fixture_event('A:view', MIDNIGHT + 60, 9101, 0, 'A', price=0),
            fixture_event('B:view:1', MIDNIGHT + 120, 9102, 0, 'B'),
            fixture_event('B:view:2', MIDNIGHT + 180, 9102, 0, 'B'),
        ]
        query = self.compare_request(history, {9102: PriorSessionItem(2, False, MIDNIGHT + 180)},
                                     expected_current_count=2)
        self.assertEqual(query['sources'][9101], ['session_interest'])
        self.assertEqual(query['sources'][9102], ['prior_visit_interest'])
        self.assertIn('cf', query['sources'][105])
        self.assertEqual(query['features'][query['items'].index(9101), FEATURES.index('price_missing')], 1)

    def test_utc_midnight_keeps_a_view_in_the_current_session_only(self):
        history = [
            fixture_event('B:cart', MIDNIGHT - 600, 9102, 1, 'B'),
            fixture_event('A:view', MIDNIGHT - 300, 9101, 0, 'A'),
        ]
        query = self.compare_request(history, {9102: PriorSessionItem(0, True, MIDNIGHT - 600)},
                                     expected_current_count=2)
        self.assertEqual(query['sources'][9101], ['session_interest'])
        self.assertIn('prior_visit_interest', query['sources'][9102])


    def test_midnight_before_at_and_after_publication(self):
        # The newer batch ends at midnight but becomes visible only after 00:05.
        old = InterestBatch(MIDNIGHT - DAY, MIDNIGHT - DAY + 60)
        new = InterestBatch(MIDNIGHT, REQUEST_TIME + .125)
        views = [fixture_event(f'view-{i}', MIDNIGHT - 100 + i, 100 + i, 0, 'B') for i in range(25)]
        for ts, expected in ((REQUEST_TIME, 25), (REQUEST_TIME + .125, 25), (REQUEST_TIME + .126, 20)):
            with self.subTest(ts=ts):
                rows = [*views, fixture_event('home', ts, 900, 1, 'A')]
                prior, _ = prepare_team_training_request(rows, 'home', load_policy(), {},
                    interest_batches=(new, old), browser_purchases=())
                self.assertEqual(set(prior.items), set(range(125 - expected, 125)))
                self.assertTrue(all(item.view_count == 1 for item in prior.items.values()))

    def test_no_visible_batch_reads_only_yesterday_and_today(self):
        rows = [fixture_event('older', MIDNIGHT - DAY - 1, 7, 1, 'B'),
                fixture_event('yesterday', MIDNIGHT - DAY, 8, 0, 'B'),
                fixture_event('today', MIDNIGHT, 8, 1, 'B'),
                fixture_event('request', REQUEST_TIME, 10, 0, 'A')]
        for batches in ((), (InterestBatch(MIDNIGHT, REQUEST_TIME + 10),)):
            prior, _ = prepare_team_training_request(rows, 'request', load_policy(), {},
                interest_batches=batches, browser_purchases=())
            self.assertEqual(prior.items, {8: PriorSessionItem(1, True, MIDNIGHT)})
        for invalid in (InterestBatch(MIDNIGHT + 1, REQUEST_TIME), InterestBatch(MIDNIGHT, MIDNIGHT - 1)):
            with self.assertRaises(ValueError):
                prepare_team_training_request(rows, 'request', load_policy(), {},
                    interest_batches=(invalid,), browser_purchases=())

    def test_batch_cut_uses_source_order_for_simultaneous_products(self):
        rows = [fixture_event(f'view-{i}', MIDNIGHT - 1, i, 0, 'B') for i in range(1, 22)]
        rows.append(fixture_event('request', REQUEST_TIME, 100, 1, 'A'))
        prior, _ = prepare_team_training_request(rows, 'request', load_policy(), {},
            interest_batches=VISIBLE_BATCHES, browser_purchases=())
        self.assertEqual(set(prior.items), set(range(2, 22)))

    def test_delayed_home_reconstruction_matches_online_features_and_excludes_future(self):
        clock = REQUEST_TIME + 600
        config = load_policy()
        rows = [fixture_event('A:first', REQUEST_TIME - 20, 10, 0, 'A'),
                fixture_event('A:last', REQUEST_TIME, 11, 1, 'A'),
                fixture_event('B:cart', clock - 2, 13, 1, 'B'),
                fixture_event('B:future', clock + 1, 14, 1, 'B')]
        prior, offline = prepare_team_training_request(rows, 'A:last', config, {},
            interest_batches=VISIBLE_BATCHES, browser_purchases=(), feature_read_at=clock)
        expected = TeamPriorInterest('A:last', 1, 'A', clock, {13: PriorSessionItem(0, True, clock - 2)})
        self.assertEqual(prior, expected)
        state = PriceState(config)
        first, anchor, other = iter_team_events(rows[:-1])
        for event in (first, anchor, other):
            state.observe(event)
        online = request_team_candidates(state, anchor, {}, tuple(config['request_weights']),
            prior_interest=expected, current_events=(first, anchor), feature_read_at=clock,
            user_purchases=(), browser_purchases=())
        self.assertEqual(offline['items'], online['items'])
        self.assertEqual(offline['sources'], online['sources'])
        np.testing.assert_array_equal(offline['features'], online['features'])
        self.assertNotIn(14, online['items'])
        intervening = fixture_event('A:newer', clock, 20, 0, 'A')
        with self.assertRaisesRegex(ValueError, 'end at this request'):
            prepare_team_training_request([*rows[:-1], intervening], 'A:last', config, {},
                interest_batches=VISIBLE_BATCHES, browser_purchases=(), feature_read_at=clock)

    def test_same_clock_home_uses_only_rows_visible_at_the_read(self):
        at = REQUEST_TIME
        config = load_policy()
        catalog = [fixture_event(f'catalog:{item}', at - 1, item, 0, 'catalog', user=2)
                   for item in [*range(1, 106), 9101, 9102]]
        anchor_row = fixture_event('web:A:last', at, 9200, 1, 'A')
        rows = [*catalog, fixture_event('web:B:first', at, 9102, 1, 'B'), anchor_row,
                fixture_event('web:B:cart', at, 9101, 1, 'B'),
                fixture_event('web:B:buy', at, 9102, 2, 'B')]
        through_anchor = len(rows) - 2
        # Each home prefix represents the rows applied at that read's revision.
        # The action-triggered request may receive the whole source stream.
        cases = [
            ('action', None, len(rows), through_anchor, False, False),
            ('home_before_cart', at, through_anchor, through_anchor, False, False),
            ('home_after_cart', at, through_anchor + 1, through_anchor + 1, True, False),
            ('home_after_purchase', at, len(rows), len(rows), True, True),
        ]
        for name, clock, supplied, applied, cart_visible, bought in cases:
            with self.subTest(name=name):
                expected_items = {9102: PriorSessionItem(0, True, at)}
                if cart_visible:
                    expected_items[9101] = PriorSessionItem(0, True, at)
                expected = TeamPriorInterest('web:A:last', 1, 'A', at, expected_items)
                prior, offline = prepare_team_training_request(
                    rows[:supplied], 'web:A:last', config, {}, browser_purchases=(),
                    interest_batches=(), feature_read_at=clock)
                self.assertEqual(prior, expected)

                state = PriceState(config)
                events = list(iter_team_events(rows[:applied]))
                for event in events:
                    state.observe(event)
                anchor = events[through_anchor - 1]
                online = request_team_candidates(
                    state, anchor, {}, tuple(config['request_weights']), prior_interest=expected,
                    current_events=[anchor], user_purchases={9102} if bought else set(),
                    browser_purchases=(), feature_read_at=clock)
                self.assertEqual(offline['items'], online['items'])
                self.assertEqual(offline['sources'], online['sources'])
                self.assertEqual(offline['excluded'], online['excluded'])
                self.assertEqual(offline['features'].shape, (100, 18))
                np.testing.assert_array_equal(offline['features'], online['features'])
                self.assertEqual(9101 in offline['items'], cart_visible)
                if cart_visible:
                    self.assertIn('prior_visit_interest', offline['sources'][9101])
                self.assertEqual(9102 in offline['items'], not bought)

    def test_same_clock_home_rejects_an_anchor_superseded_in_the_visible_session(self):
        rows = [fixture_event('web:A:first', REQUEST_TIME, 10, 0, 'A'),
                fixture_event('web:A:latest', REQUEST_TIME, 11, 1, 'A')]
        with self.assertRaisesRegex(ValueError, 'end at this request'):
            prepare_team_training_request(rows, 'web:A:first', load_policy(), {},
                                          interest_batches=(), browser_purchases=(),
                                          feature_read_at=REQUEST_TIME)

    def capped_history(self):
        history = [
            fixture_event('Q:cart', MIDNIGHT - 4000, 2001, 1, 'B'),
            fixture_event('P:view:other', MIDNIGHT - 3700, 2000, 0, 'B'),
            fixture_event('P:view:current', MIDNIGHT - 800, 2000, 0, 'A'),
        ]
        expected_items = {2000: PriorSessionItem(1, False, MIDNIGHT - 3700)}
        for index in range(9):
            item, ts = 1101 + index, MIDNIGHT - 790 + index
            history.append(fixture_event(f'cart:{item}', ts, item, 1, 'B'))
            expected_items[item] = PriorSessionItem(0, True, ts)
        for index in range(20):
            item, ts = 1001 + index, MIDNIGHT - 700 + index
            history.append(fixture_event(f'view:{item}', ts, item, 0, 'B'))
            expected_items[item] = PriorSessionItem(1, False, ts)
        return history, expected_items

    def test_yesterday_does_not_refill_after_same_session_is_removed(self):
        history, expected_items = self.capped_history()
        query = self.compare_request(history, expected_items, expected_current_count=2)
        self.assertEqual(query['sources'][2000], ['session_interest'])
        self.assertNotIn(2001, query['items'])

    def test_same_day_merge_keeps_the_thirty_first_product(self):
        history, expected_items = self.capped_history()
        history.append(fixture_event('C:cart', MIDNIGHT + 100, 2002, 1, 'C'))
        expected_items[2002] = PriorSessionItem(0, True, MIDNIGHT + 100)
        query = self.compare_request(history, expected_items, expected_current_count=2)
        self.assertEqual(query['sources'][2002], ['prior_visit_interest'])

    def test_reconstruction_uses_seven_utc_days_and_respects_same_second_order(self):
        start = MIDNIGHT - 7 * DAY
        history = [
            fixture_event('too-early', start - 1, 9100, 1, 'B'),
            fixture_event('first-day', start, 9101, 1, 'B'),
            fixture_event('same-second-before', REQUEST_TIME, 9102, 1, 'C'),
        ]
        after = [
            fixture_event('same-second-after', REQUEST_TIME, 9103, 1, 'D'),
            fixture_event('future-purchase', REQUEST_TIME + 1, 9101, 2, 'A'),
        ]
        query = self.compare_request(history, {
            9101: PriorSessionItem(0, True, start),
            9102: PriorSessionItem(0, True, REQUEST_TIME),
        }, expected_current_count=1, after_request=after)
        self.assertNotIn(9100, query['items'])
        self.assertNotIn(9103, query['items'])
        self.assertIn('prior_visit_interest', query['sources'][9101])
