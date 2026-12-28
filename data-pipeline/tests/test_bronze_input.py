from datetime import datetime, timezone
import unittest

from data06.bronze_input import TABLE, extract, source, validate, window


class BronzeInputTests(unittest.TestCase):
    def setUp(self):
        self.pin = dict(uri="s3a://test/silver/shop_events/writer-a/bronze_feedback", version=40)
        self.start = datetime(2019, 11, 1, tzinfo=timezone.utc)
        self.end = datetime(2019, 11, 21, tzinfo=timezone.utc)
        self.base = dict(run_id="run", start=self.start.isoformat(), cutoff=self.end.isoformat(),
                         bronze_feedback=self.pin)

    def test_pinned_version(self):
        for v in (0, 40):
            pin = dict(self.pin, version=v)
            self.assertEqual(source({TABLE: pin}), pin)
        for v in (None, True, -1, "40", 1.0):
            with self.assertRaises(ValueError):
                source({TABLE: dict(self.pin, version=v)})

    def test_reject_wrong_table(self):
        for name in ("feedback_raw", "logs", "../bronze_feedback", "bronze_feedback?key=x"):
            with self.assertRaises(ValueError):
                source({TABLE: dict(self.pin, uri="s3a://test/writer/" + name)})

    def test_frozen_plan(self):
        validate(dict(base=self.base, tables={TABLE: self.pin}), self.base)
        for tables in ({"feedback_logs": self.pin}, {TABLE: dict(self.pin, version=39)},
                       {TABLE: self.pin, "feedback_raw": self.pin}):
            with self.assertRaises(ValueError):
                validate(dict(base=self.base, tables=tables), self.base)

    def test_window_before_spark(self):
        window(self.base, "run", self.start, self.end)
        for run, start, end in (("other", self.start, self.end), ("run", self.start, self.start),
                                ("run", self.start.replace(tzinfo=None), self.end),
                                ("run", self.start, self.end.replace(day=20))):
            with self.assertRaises(ValueError):
                extract(None, self.base, run, start, end)
