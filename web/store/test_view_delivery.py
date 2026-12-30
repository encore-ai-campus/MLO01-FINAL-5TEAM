"""상품 조회 발행 전에만 재시도하고 브로커 확인은 한 번만 받는다."""
from threading import current_thread
from unittest.mock import patch

from django.db import OperationalError
from django.test import SimpleTestCase
from kafka.errors import KafkaTimeoutError


from . import test_screen_events as fixtures


class ViewDeliveryTests(SimpleTestCase):
    setUp = fixtures.ScreenViewTests.setUp
    redis_reply = fixtures.ScreenViewTests.redis_reply
    post_event = fixtures.ScreenViewTests.post_event

    def test_reconnect_before_publish_preserves_product_and_time(self):
        error = OperationalError("connection lost")
        error.sqlstate = "08006"
        self.catalog.side_effect = [error, {self.card["id"]: self.card}]
        with patch("django.db.backends.postgresql.base.DatabaseWrapper.close") as close:
            response = self.post_event()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.catalog.call_count, 2)
        self.assertEqual(*self.catalog.call_args_list)
        close.assert_called_once()
        self.producer.send.assert_called_once()

    def test_exhausted_retry_never_sends_or_invents_receipt(self):
        self.catalog.side_effect = OperationalError("disconnect")
        with patch("django.db.backends.postgresql.base.DatabaseWrapper.close"):
            response = self.post_event()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.catalog.call_count, 2)
        self.assertNotIn("offset", response.json())
        self.producer.send.assert_not_called()

    def test_catalog_uses_bounded_read_workers(self):
        def card(*args):
            self.assertTrue(current_thread().name.startswith("view-catalog"))
            return {self.card["id"]: self.card}
        self.catalog.side_effect = card
        self.assertEqual(self.post_event().status_code, 200)

    def test_ack_after_three_seconds_uses_same_future(self):
        receipt = self.delivery.get.return_value
        def delayed(timeout):
            if timeout < 4.5:
                raise KafkaTimeoutError()
            return receipt
        self.delivery.get.side_effect = delayed
        response = self.post_event()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["offset"], 41)
        self.producer.send.assert_called_once()
        self.delivery.get.assert_called_once()


