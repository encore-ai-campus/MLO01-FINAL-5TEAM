import unittest
from dataclasses import replace
from math import log1p

import numpy as np

from reco.core import Event, FEATURES, targets, timestamp
from reco.evaluate_cumulative import assign_sessions
from ml.rec_model.data_prep.team_sessions import iter_team_events, prepare_team_sessions
from ml.rec_model.price_policy import request_candidates
from ml.rec_model.price_policy import PriceState
from reco.team_replay import load_policy


def row(number, when, item, action, session_id, *, raw_session='browser-raw', user=1):
    event = Event(f'fixture:{number}', timestamp(when), number, 'fixture', user, item, action,
                  'fixture', 'fixture', 10.0, raw_session)
    return event, session_id


class TeamSessionIdTest(unittest.TestCase):
    def request_inputs(self, rows, event_id):
        config = load_policy()
        state = PriceState(config)
        for event in iter_team_events(rows):
            state.observe(event)
            if event.event_id == event_id:
                inputs = request_candidates(state, event, {}, tuple(config['request_weights']))
                prior_count = sum('prior_visit_interest' in sources for sources in inputs['sources'].values())
                return state, event, inputs, prior_count
        self.fail('Request not found')

    def test_two_browsers_keep_separate_sessions_and_training_truth(self):
        rows = [
            row(1, '2019-11-01T12:00:00Z', 101, 0, '000A'),
            row(2, '2019-11-01T12:01:00Z', 102, 0, '000B'),
            row(3, '2019-11-01T12:02:00Z', 103, 1, '000A'),
            row(4, '2019-11-01T12:02:01Z', 102, 2, '000B'),
            row(5, '2019-11-01T12:02:02Z', 101, 2, '000A'),
        ]
        events, sessions = prepare_team_sessions(rows)
        self.assertEqual([len(sessions[key]) for key in ('000A', '000B')], [3, 2])
        self.assertEqual([e.session for e in events], ['000A', '000B', '000A', '000B', '000A'])
        self.assertTrue(all(original.session == '' for original, _ in rows))
        self.assertEqual(events[1].raw_session, rows[1][0].raw_session)
        raw_events = [replace(original) for original, _ in rows]
        self.assertEqual(len(assign_sessions(raw_events, 1800, 'over')), 1)

        state, request, inputs, prior_count = self.request_inputs(rows, 'fixture:3')
        history, current, _ = state.context(request)
        self.assertEqual([e.item for e in current], [101, 103])
        self.assertEqual([e.item for e in history if e.session != request.session], [102])
        self.assertEqual(request.session, '000A')
        np.testing.assert_allclose(inputs['features'][:, FEATURES.index('session_actions_log')], log1p(2))
        self.assertNotIn('session_interest', inputs['sources'][102])
        self.assertNotIn('prior_visit_interest', inputs['sources'][102])
        self.assertEqual(prior_count, 0)
        truth, _ = targets(sessions['000A'], events[2], state.metadata.keys(), inputs['excluded'])
        self.assertEqual(truth, {101})

    def test_same_session_survives_utc_midnight_and_raw_id_change(self):
        rows = [
            row(1, '2019-11-01T23:55:00Z', 101, 0, '000A', raw_session='before'),
            row(2, '2019-11-02T00:05:00Z', 103, 1, '000A', raw_session='after'),
        ]
        events, sessions = prepare_team_sessions(rows)
        self.assertEqual(list(sessions), ['000A'])
        self.assertEqual([e.raw_session for e in events], ['before', 'after'])
        state, request, inputs, prior_count = self.request_inputs(rows, 'fixture:2')
        history, current, _ = state.context(request)
        self.assertEqual(sum(e.item == 101 and e.action == 0 for e in current), 1)
        self.assertEqual(sum(e.item == 101 and e.session != request.session for e in history), 0)
        self.assertIn('session_interest', inputs['sources'][101])
        self.assertEqual(prior_count, 0)

    def test_rejects_missing_team_id_even_if_raw_id_exists(self):
        event, _ = row(1, '2019-11-01T12:00:00Z', 101, 0, '000A')
        for missing in (None, '', '  ', 123):
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, 'team session_id'):
                prepare_team_sessions([(event, missing)])

    def test_keeps_input_order_for_events_at_the_same_utc_second(self):
        when = '2019-11-01T12:00:00Z'
        events, _ = prepare_team_sessions([
            row(2, when, 101, 0, '000B'),
            row(1, when, 102, 0, '000A'),
        ])
        self.assertEqual([(e.event_id, e.order) for e in events], [('fixture:2', 0), ('fixture:1', 1)])

    def test_rejects_unsorted_events_and_cross_user_session_groups(self):
        first = row(1, '2019-11-01T12:00:00Z', 101, 0, '000A')
        second = row(2, '2019-11-01T12:01:00Z', 102, 0, '000A', user=2)
        with self.assertRaisesRegex(ValueError, 'event-time order'):
            prepare_team_sessions([second, first])
        with self.assertRaisesRegex(ValueError, 'more than one user'):
            prepare_team_sessions([first, second])
