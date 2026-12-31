import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from store import chat


class ChatErrors(SimpleTestCase):
    def submit(self, value):
        from preview323 import web_auth323 as auth
        request = RequestFactory().post("/", value, content_type="application/json", HTTP_X_LOGIN_SCOPE="s")
        request.user = SimpleNamespace(login_scope="s")
        ctx = {"pending": False, "raw_session_id": "guest", "last_action_position": None}
        with patch.multiple(auth, account_unavailable=lambda _: False, realtime_allowed=lambda _: True,
                            screen_inputs=lambda _: ctx, guest_id=lambda _: 1, session_scope=lambda *a: "s"):
            return auth.chat_view(lambda p: chat.JsonResponse(p))(request)

    def test_trim_before_forward(self):
        question = "가" * 350
        self.assertEqual(json.loads(self.submit({"question": " "+question+" "}).content)["question"], question)

    def test_malformed(self):
        for raw in ['{"question":"a","question":"b"}', '{"question":"\\u0000"}',
                    '{"question":"\\ud800"}', '{"question":"\\u200b"}', "["*1100 + "]"*1100,
                    '{"question":true}', '{"reset":1}', '{"question":"  "}', '{"question":"'+('a'*351)+'"}']:
            with self.subTest(raw=raw[:25]):
                self.assertEqual(self.submit(raw).status_code, 400)

    def test_broken_response(self):
        for obj in [{}, {"message": "  ", "products":[]}, {"message":"ok","products":[{}]},
                    {"message":"ok","ids":[1],"products":[]}, {"reset":True}]:
            obj.setdefault("labels", [])
            with self.subTest(obj=obj), patch.object(chat, "_call_api", return_value=obj):
                self.assertEqual(chat.transport({"reset":False}).status_code, 503)
