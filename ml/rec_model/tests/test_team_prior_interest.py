from dataclasses import replace
import unittest

from ml.rec_model.candidates.team_prior_interest import PriorSessionItem, TeamPriorInterest
from reco.core import Event, FEATURES, timestamp
from ml.rec_model.data_prep.team_sessions import iter_team_events
from ml.rec_model.inference import request_team_candidates
from ml.rec_model.price_policy import request_candidates
from ml.rec_model.price_policy import PriceState
from reco.team_replay import load_policy


class TeamPriorInterestTest(unittest.TestCase):
    def setUp(self):
        self.config = {**load_policy(), 'direct_items': 1}
        self.state = PriceState(self.config)
        day = timestamp('2019-11-02T00:00:00Z')
        rows = [(day - 900, 2, item, 0, 'catalog') for item in [*range(1, 106), 9104, 9105]]
        rows += [
            (day - 600, 1, 9101, 0, 'browser-B'),
            (day - 590, 1, 9102, 0, 'browser-B'),
            (day - 580, 1, 9102, 0, 'browser-B'),
            (day - 300, 1, 9103, 0, 'browser-A'),
            (day - 290, 1, 9103, 0, 'browser-A'),
            (day + 300, 1, 9200, 1, 'browser-A'),
        ]
        events = ((Event(f'fixture:{order}', ts, order, 'fixture', user, item, action,
                         'fixture', 'fixture', 10., 'raw'), session_id)
                  for order, (ts, user, item, action, session_id) in enumerate(rows))
        self.events = list(iter_team_events(events))
        for event in self.events:
            self.state.observe(event)
        self.request = event
        self.weights = tuple(self.config['request_weights'])

    def interest(self, items):
        request = self.request
        return TeamPriorInterest(request.event_id, request.user, request.session, request.ts, items)

    def candidates(self, aggregate):
        return request_team_candidates(self.state, self.request, {}, self.weights, prior_interest=aggregate,
                                       current_events=[e for e in self.events if e.session == self.request.session],
                                       user_purchases=(), browser_purchases=())

    def prior_items(self, candidates):
        return [item for item in candidates['items'] if 'prior_visit_interest' in candidates['sources'][item]]

    def test_uses_only_supplied_counts_without_current_session_or_raw_history(self):
        ts = self.request.ts
        aggregate = self.interest({
            9101: PriorSessionItem(2, False, ts - 600),
            9103: PriorSessionItem(1, False, ts - 700),
        })
        current = self.state.context(self.request)[1]
        self.assertEqual([event.item for event in current], [9103, 9103, 9200])
        query = self.candidates(aggregate)
        self.assertEqual(self.prior_items(query), [9101])
        self.assertEqual(query['features'].shape, (100, len(FEATURES)))
        legacy_query = request_candidates(self.state, self.request, {}, self.weights)
        self.assertEqual(self.prior_items(legacy_query), [9102])

    def test_empty_aggregate_leaves_direct_candidates_without_history_fallback(self):
        self.config['direct_items'] = 20
        query = self.candidates(self.interest({}))
        self.assertEqual(self.prior_items(query), [])
        self.assertIn('session_interest', query['sources'][9103])
        legacy_query = request_candidates(self.state, self.request, {}, self.weights)
        self.assertEqual(self.prior_items(legacy_query), [9102])

    def test_previous_actions_on_same_product_can_qualify_independently(self):
        ts = self.request.ts
        query = self.candidates(self.interest({9103: PriorSessionItem(2, False, ts - 700)}))
        self.assertEqual(self.prior_items(query), [9103])
        self.config['direct_items'] = 20
        query = self.candidates(self.interest({9103: PriorSessionItem(2, False, ts - 700)}))
        self.assertIn('session_interest', query['sources'][9103])
        self.assertEqual(self.prior_items(query), [])
        self.assertEqual(query['items'].count(9103), 1)

    def test_keeps_valid_items_beyond_thirty_and_uses_model_candidate_order(self):
        ts = self.request.ts
        self.config['demo_prior_visit_candidate_limit'] = 2
        items = {item: PriorSessionItem(1, False, ts - 600) for item in range(1, 31)}
        items.update({9105: PriorSessionItem(0, True, ts - 3),
                      9104: PriorSessionItem(0, True, ts - 3),
                      9101: PriorSessionItem(2, False, ts - 1),
                      9999: PriorSessionItem(0, True, ts - 2)})
        self.assertEqual(self.prior_items(self.candidates(self.interest(items))), [9104, 9105])

    def test_rejects_wrong_request_binding_or_invalid_aggregate_values(self):
        with self.assertRaisesRegex(ValueError, 'requires a prior session aggregate'):
            self.candidates(None)
        aggregate = self.interest({})
        for field, value in [('event_id', 'another-event'), ('user', 2),
                             ('session_id', 'browser-B'), ('as_of', aggregate.as_of - 1)]:
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'must match'):
                self.candidates(replace(aggregate, **{field: value}))
        for entry in (PriorSessionItem(-1, False, aggregate.as_of),
                      PriorSessionItem(2, False, aggregate.as_of + 1)):
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, 'Invalid point-in-time'):
                self.candidates(self.interest({9101: entry}))
