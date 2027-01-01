from unittest.mock import patch

from django.test import SimpleTestCase

from store import chat


class ChatDeadline(SimpleTestCase):
    def test_chat_leaves_time_for_rendering(self):
        response = {"message": "조건을 알려 주세요", "ids": [], "products": [], "labels": []}
        with patch.object(chat, "_call_api", return_value=response) as api:
            chat.transport({"reset": False, "question": "가방"})
            api.assert_called_once()
            self.assertLess(api.call_args.kwargs["timeout"], 5)
