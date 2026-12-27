import json
import unittest

from experiments.aws_integration_trace import STEPS, prep, trace, verify_home


class IntegrationTraceTest(unittest.TestCase):
    def setUp(self):
        self.proof = {"source": [], "refined": []}
        self.lines = []
        for i in range(1, 4):
            v = dict(event_id=f"e{i}", event_type="view", product_id=str(i), source="web")
            t = i * 100
            self.proof["source"].append(dict(partition=0, offset=i, timestamp=[2, t], v=v))
            refined = dict(v, product_id=i, run_id="live", session_id="e1", status="accepted",
                           origin_partition=0, origin_offset=i, origin_broker_ms=t, decision_ms=t+2)
            self.proof["refined"].append(dict(timestamp=[2, t+4], v=refined))
            self.lines.append("DATA06_LATENCY " + json.dumps([t, t+2, t+4, t+6]))
        self.screen = dict(view_ids=["e1", "e2", "e3"],
                           redis=dict(key="rec:feat:session:e1", features='{"last_event_id":"e3"}',
                                      feature_revision="live:0:3"))
        for i, key in enumerate(("before", "after"), 2):
            self.screen[key] = dict(request_id=f"r{i}", session_id="e1", is_fallback=False,
                                    feature_revision=f"live:0:{i}", recommendations=[i])

    def rows(self):
        return trace(self.proof, self.lines, "live")

    def test_third_view(self):
        self.assertEqual(verify_home(self.rows(), self.screen)["third_event_id"], "e3")

    def test_missing(self):
        self.proof["refined"].pop()
        self.assertRaises(ValueError, self.rows)

    def test_duplicate(self):
        self.proof["source"].append(self.proof["source"][0])
        self.assertRaises(ValueError, self.rows)

    def test_ambiguous_ack(self):
        self.lines.append(self.lines[0])
        self.assertRaises(ValueError, self.rows)

    def test_missing_ack(self):
        self.lines.pop()
        self.assertRaises(ValueError, self.rows)

    def test_positions(self):
        self.lines.append("DATA06_REDIS_APPLIED [[0,1,100,106],[0,2,200,206],[0,3,300,306]]")
        self.assertEqual(self.rows()["e3"]["match"], "position")
        self.lines.append("DATA06_REDIS_APPLIED [[0,3,300,306]]")
        self.assertRaises(ValueError, self.rows)

    def test_wrong_run(self):
        self.assertRaises(ValueError, trace, self.proof, self.lines, "other")

    def test_stale_or_fallback(self):
        for name, value in (("feature_revision", "live:0:2"), ("is_fallback", True),
                            ("recommendations", ["2"]), ("session_id", "other")):
            screen = dict(self.screen, after={**self.screen["after"], name: value})
            self.assertRaises(ValueError, verify_home, self.rows(), screen)

    def test_stale_redis(self):
        self.screen["redis"]["features"] = {"last_event_id": "e2"}
        self.assertRaises(ValueError, verify_home, self.rows(), self.screen)

    def test_prep(self):
        records = [dict(step=s, start_ms=i*10, end_ms=i*10+9, reference=s) for i, s in enumerate(STEPS)]
        self.assertEqual(sum(r["elapsed_ms"] for r in prep(records)), 63)
        self.assertRaises(ValueError, prep, records[:-1])
        self.assertRaises(ValueError, prep, records[::-1])
