from unittest.mock import patch

from django.test import SimpleTestCase

from store import chat


class ChatRecovery(SimpleTestCase):
    def test_timeout_no_second_post(self):
        with patch.object(chat,"_call_api",side_effect=TimeoutError("private")) as api:
            result = chat.transport({"reset":False})
            self.assertEqual((result.status_code,api.call_count), (503,1))
            self.assertNotIn(b"private",result.content)

    def test_valid(self):
        for obj in [{"message":"조건을 알려 주세요","ids":[],"products":[],"labels":[]},
                    {"reset":True},{"message":"추천","labels":[],"ids":[3],"products":[{"id":3,"label":"상품"}]}]:
            with patch.object(chat,"_call_api",return_value=obj):
                self.assertEqual(chat.transport({"reset":obj.get("reset",False)}).status_code,200)
