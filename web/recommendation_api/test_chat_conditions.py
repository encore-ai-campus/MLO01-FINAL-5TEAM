import unittest
from datetime import datetime


class ChatTests(unittest.TestCase):
    def test_not_washable(self):
        from chat_conditions import resolve_attribute

        self.assertIsNone(resolve_attribute("물에 강한 운동화", ["세탁 가능=예", "물 세척=예"],
                                            {"세탁 가능=예", "물 세척=예"}))
        self.assertEqual(resolve_attribute("물에 강한 운동화", ["세탁 가능=예"],
                                           {"세탁 가능=예", "방수=예"}), "방수=예")

    def test_unknown_conflicting_and_negated(self):
        from chat_conditions import resolve_attribute

        options = {"방수=예", "방수=아니오", "소재=가죽"}
        for question in ("멋진 신발", "방수 말고", "방수가 아닌 신발", "방수랑 가죽", "방수 안 되는 것"):
            self.assertIsNone(resolve_attribute(question, list(options), options))
        self.assertEqual(resolve_attribute("방수 기능 없음", list(options), options), "방수=아니오")
        self.assertIsNone(resolve_attribute("방수 운동화", ["방수=예"], {"세탁 가능=예"}))

    def test_redaction(self):
        from chat_conditions import safe_question

        self.assertEqual(safe_question("a.b+test@a.kr 010-1234-5678 02 123 4567"), "[이메일] [전화] [전화]")

    def test_evidence_is_strictly_earlier_and_not_stale(self):
        from chat_conditions import behavior_evidence

        row = dict(cutoff_utc="2019-11-08T00:00:00Z", viewed_sessions=30, view_to_purchase=0.5)
        for ts in ("2019-11-08T00:00:00Z", "2019-11-07T23:59:59Z", "2019-11-09T00:00:01Z"):
            self.assertIsNone(behavior_evidence(row, datetime.fromisoformat(ts)))
        usable = behavior_evidence(row, datetime.fromisoformat("2019-11-09T00:00:00Z"))
        self.assertIsNone(usable["view_to_purchase"])
        self.assertIsNone(behavior_evidence(None, datetime.now()))
        self.assertIsNone(behavior_evidence(row, datetime.now()))
