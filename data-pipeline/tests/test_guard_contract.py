"""Final check selection and lease ownership without a Redis service."""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))


class LeaseContract(unittest.TestCase):
    def test_final_event_only(self):
        from verification_session import watch, GUARD, RELEASE
        client = Mock()
        client.eval.return_value = 1
        def event(run, status='pass'):
            return 'ML_SERVICE_CHECK ' + json.dumps(dict(stage='post_switch_recommendation',
                status=status, returned=2, request_id='abc', is_fallback=False, run_id=run)) + '\n'
        lines = io.StringIO(event('00') + event('06') + event('12', 'failed'))
        self.assertFalse(watch(client, 'web', '12', lines))
        client.eval.assert_not_called()
        self.assertTrue(watch(client, 'web', '12', io.StringIO(event('12'))))
        client.eval.assert_called_once_with(RELEASE, 1, GUARD, 'web', '12')

    def test_registration_is_bounded_and_scoped(self):
        from verification_session import protect, PROTECT, GUARD
        client = Mock()
        client.hget.return_value = 'visit'
        for invalid in [0, -1, True, 604801]:
            with self.assertRaises(ValueError):
                protect(client, 'live', 'anon', '12', invalid)
        client.eval.assert_not_called()
        client.eval.return_value = 1
        protect(client, 'live', 'anon', '12', 86400)
        client.eval.assert_called_once_with(PROTECT, 4, GUARD, 'rec:feat:current_session:anon',
            'rec:feat:session:visit', 'data06:live:session_gc', 'live', '12', 'visit', '["visit","anon"]', 86400)

    def test_only_terminal_cancellation(self):
        from verification_session import terminal
        data = dict(run_id='12', stage='post_switch_recommendation', status='cancelled')
        for final in (False, True):
            line = 'FINAL_SWITCH_TERMINAL ' + json.dumps(data | {'final': final})
            self.assertEqual(terminal(line, '12'), final)
            self.assertFalse(terminal(line, '06'))
