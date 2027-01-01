"""Exercise the in-pod HTTP checks with no SSH, service, or database traffic."""
from http.client import IncompleteRead
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'argocd'))
import service_probe as probe

MODELS = [json.dumps({name + '_version': 'v1', 'bundle_sha256': 'a'*64})
          for name in ('rec_model', 'conversion_model')]
HOME = json.dumps(dict(status='fallback', is_fallback=True, fallback_reason='no_session',
                       rec_model_version='pop-20191201T000000Z-r1', recommendations=['12']))
DETAIL = json.dumps(dict(status='ok', is_fallback=False, ranking_mode='item_neighbors',
                         rec_model_version='v1', recommendations=['34']))


class ProbeRetry(unittest.TestCase):
    def setUp(self):
        self.delay = self.enterContext(patch.object(probe.time, 'sleep'))
        self.connection = self.enterContext(patch.object(probe, 'HTTPConnection'))

    def test_retryable_status_then_success_closes_old_connection(self):
        for status in (408, 429, 500, 502, 503, 504):
            with self.subTest(status=status):
                self.delay.reset_mock()
                first, second = Mock(), Mock()
                first.getresponse.return_value.status = status
                second.getresponse.return_value.status = 200
                second.getresponse.return_value.length = 2
                second.getresponse.return_value.read.return_value = b'OK'
                self.connection.side_effect = [first, second]
                self.assertEqual(probe.read_with_retry(iter(probe.RETRY_DELAYS), 8080, '/store/'), 'OK')
                self.delay.assert_called_once_with(5)
                first.close.assert_called_once()
                second.close.assert_called_once()

    def test_truncated_http_body_retries_before_decoding(self):
        response = self.connection.return_value.getresponse.return_value
        response.status = 200
        response.length = 3
        response.read.side_effect = [b'12', b'123']
        self.assertEqual(probe.read_with_retry(iter(probe.RETRY_DELAYS), 8080, '/store/'), '123')
        self.delay.assert_called_once_with(5)

    def test_permanent_http_failures_do_not_retry(self):
        for status in (400, 401, 403, 404, 422, 501):
            with self.subTest(status=status):
                self.connection.return_value.getresponse.return_value.status = status
                with patch.object(probe.Path, 'read_text', return_value='test'), \
                        self.assertRaisesRegex(ValueError, 'http-' + str(status)):
                    probe.backend()
                self.delay.assert_not_called()

    def test_model_reads_share_one_budget_per_pod(self):
        replies = [TimeoutError(), MODELS[0], ConnectionRefusedError(), IncompleteRead(b''), ConnectionResetError()]
        with patch.object(probe, 'request', side_effect=replies) as http:
            with self.assertRaises(ConnectionResetError):
                probe.backend()
        self.assertEqual([c.args[1] for c in http.call_args_list],
                         ['/internal/model-version/rec_model']*2 + ['/internal/model-version/conversion_model']*3)
        self.assertEqual(self.delay.call_args_list, [call(5), call(10), call(20)])

    def test_four_failed_attempts_propagate_last_error(self):
        self.connection.return_value.getresponse.return_value.status = 503
        with patch.object(probe.Path, 'read_text', return_value='test'), self.assertRaisesRegex(ValueError, 'http-503'):
            probe.backend()
        self.assertEqual(self.connection.call_count, 4)
        self.assertEqual(self.delay.call_args_list, [call(5), call(10), call(20)])

    def test_new_pod_starts_with_its_own_budget(self):
        replies = [TimeoutError(), TimeoutError(), TimeoutError(), *MODELS, HOME, DETAIL]
        with patch.object(probe, 'request', side_effect=replies * 2), patch.object(probe.Path, 'is_file', return_value=False):
            for _ in range(2):
                self.assertEqual(probe.backend()['conversion_model'][0], 'v1')
        self.assertEqual(self.delay.call_args_list, [call(5), call(10), call(20)] * 2)

    def test_api_retries_only_failed_model_read(self):
        replies = [MODELS[0], TimeoutError(), MODELS[1], HOME, DETAIL]
        with patch.object(probe, 'request', side_effect=replies) as http, \
                patch.object(probe.Path, 'is_file', return_value=False):
            self.assertEqual(probe.backend()['rec_model'], ['v1', 'a'*64])
        self.assertEqual(http.call_count, 5)
        self.assertEqual(http.call_args_list[1], http.call_args_list[2])
        self.delay.assert_called_once_with(5)

    def test_prediction_write_is_not_retried(self):
        replies = [*MODELS, HOME, DETAIL, TimeoutError()]
        with patch.object(probe, 'request', side_effect=replies) as http, \
                patch.object(probe.Path, 'is_file', return_value=True), \
                patch.object(probe.Path, 'read_bytes', return_value=b'{"source":"test"}'):
            with self.assertRaises(TimeoutError):
                probe.backend()
        self.assertEqual(http.call_count, 5)
        self.assertEqual(http.call_args.args[1], '/internal/conversion-predictions')
        self.delay.assert_not_called()

    def test_timeout_budget_for_each_web_or_api_pod(self):
        self.enterContext(patch.object(probe.Path, 'read_text', return_value='test'))
        for check in (probe.frontend, probe.backend):
            with self.subTest(service=check.__name__):
                self.connection.reset_mock()
                self.delay.reset_mock()
                self.connection.return_value.getresponse.side_effect = TimeoutError()
                with self.assertRaises(TimeoutError):
                    check()
                self.assertEqual(self.connection.call_count, 4)
                self.assertEqual([c.kwargs['timeout'] for c in self.connection.call_args_list], [30]*4)
                self.assertEqual(self.delay.call_args_list, [call(5), call(10), call(20)])

    def test_web_reads_share_budget_without_replaying_successes(self):
        page = '<a class="product-card-link" href="/store/products/foo/">'
        replies = [TimeoutError(), page, TimeoutError(), 'css', TimeoutError(), TimeoutError()]
        with patch.object(probe, 'request', side_effect=replies) as http, self.assertRaises(TimeoutError):
            probe.frontend()
        self.assertEqual([c.args[1] for c in http.call_args_list],
                         ['/store/']*2 + ['/static/storefront.css']*2 + ['/store/products/foo/']*2)
        self.assertEqual(self.delay.call_args_list, [call(5), call(10), call(20)])

    def test_detail_timeout_does_not_repeat_home(self):
        replies = [*MODELS, HOME, TimeoutError(), DETAIL]
        with patch.object(probe, 'request', side_effect=replies) as http, \
                patch.object(probe.Path, 'is_file', return_value=False):
            probe.backend()
        self.assertEqual(http.call_count, 5)
        self.assertEqual(http.call_args_list[-2], http.call_args_list[-1])
        self.delay.assert_called_once_with(5)

    def test_invalid_content_is_not_retried(self):
        with patch.object(probe, 'request', side_effect=[MODELS[0], 'not-json']) as http:
            with self.assertRaises(json.JSONDecodeError):
                probe.backend()
            self.assertEqual(http.call_count, 2)
        self.delay.assert_not_called()
