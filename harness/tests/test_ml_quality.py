"""ML 품질 유지 검사 시험. pytest와 unittest 모두로 돌릴 수 있다."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.ml_quality import check


def _quiet(func, *args):
    # 팀 코드가 출력하는 진행 문구를 시험 출력에서 숨긴다.
    with contextlib.redirect_stdout(io.StringIO()):
        return func(*args)


BASE = {"r1": [1, 2, 3], "r2": [4, 5, 6], "r3": [7, 8, 9]}


class JudgementTest(unittest.TestCase):
    def test_same_rankings_pass(self):
        self.assertEqual(check.ranking_diffs(BASE, {k: list(v) for k, v in BASE.items()}), [])

    def test_swapping_two_items_in_one_request_fails(self):
        current = {k: list(v) for k, v in BASE.items()}
        current["r2"][0], current["r2"][1] = current["r2"][1], current["r2"][0]
        problems = check.ranking_diffs(BASE, current)
        self.assertEqual(len(problems), 1)
        self.assertIn("r2", problems[0])

    def test_missing_request_fails(self):
        problems = check.ranking_diffs(BASE, {k: v for k, v in BASE.items() if k != "r3"})
        self.assertEqual(len(problems), 1)
        self.assertIn("r3", problems[0])

    def test_extra_request_fails(self):
        problems = check.ranking_diffs(BASE, {**BASE, "r4": [1]})
        self.assertEqual(len(problems), 1)
        self.assertIn("r4", problems[0])

    def test_message_names_first_changed_request(self):
        current = {"r1": [1, 2, 3], "r2": [5, 4, 6], "r3": [8, 7, 9]}
        problems = check.ranking_diffs(BASE, current)
        self.assertIn("r2", problems[0])
        self.assertNotIn("r3", problems[0])

    def test_many_changes_are_summarized(self):
        base = {f"r{i}": [i] for i in range(6)}
        current = {f"r{i}": [i + 100] for i in range(6)}
        problems = check.ranking_diffs(base, current)
        self.assertEqual(len(problems), 4)
        self.assertIn("모두 6건", problems[-1])

    def test_mean_metrics_averages_without_rounding(self):
        rows = [{"ndcg": 0.1, "recall": 0.0}, {"ndcg": 0.2, "recall": 1.0}]
        self.assertEqual(check.mean_metrics(rows), {"ndcg": 0.15000000000000002, "recall": 0.5})
        with self.assertRaises(ValueError):
            check.mean_metrics([])

    def test_baseline_without_rankings_fails(self):
        result = {"sample_sha256": "x", "rankings": BASE}
        problems = check.baseline_problems({"sample_sha256": "x", "metrics": {}}, result)
        self.assertEqual(len(problems), 1)
        self.assertIn("추천 목록", problems[0])

    def test_baseline_with_same_rankings_passes(self):
        result = {"sample_sha256": "x", "rankings": BASE}
        self.assertEqual(check.baseline_problems({"sample_sha256": "x", "rankings": BASE}, result), [])

    def test_changed_sample_fails(self):
        result = {"sample_sha256": "y", "rankings": BASE}
        self.assertTrue(check.baseline_problems({"sample_sha256": "x", "rankings": BASE}, result))

    def test_environment_warning(self):
        env = {"python": "3.12.0", "numpy": "2.0.0"}
        self.assertIsNone(check.environment_warning(env, dict(env)))
        self.assertIsNone(check.environment_warning(None, env))
        self.assertIn("경고", check.environment_warning(env, {"python": "3.13.0", "numpy": "2.0.0"}))

    def test_report_contains_notice_and_both_metrics(self):
        interval = {"mean_delta": 0.01, "ci95": [-0.02, 0.03]}
        text = check.report_markdown(
            base_metrics={"ndcg": 0.2, "recall": 0.3}, cur_metrics={"ndcg": 0.21, "recall": 0.3},
            intervals={"ndcg": interval, "recall": {"mean_delta": 0.0, "ci95": [None, None]}},
            verdict={"criteria": [{"metric": "ndcg", "value": 0.01, "operator": ">=", "threshold": 0.0, "passed": True}],
                     "reason": "hold"},
            seg_rows=[["사용자", "기존 사용자", "0", "표본에 없음", "", "", ""]],
            changed=1, total=3, env_note=None)
        self.assertIn(check.NOTICE, text)
        self.assertIn("NDCG@10", text)
        self.assertIn("Recall@10", text)

    def test_time_order_passes_when_training_ends_first(self):
        self.assertIsNone(check.leak_problem(100, 101))

    def test_time_overlap_fails(self):
        self.assertIsNotNone(check.leak_problem(101, 101))
        self.assertIsNotNone(check.leak_problem(200, 101))

    def test_sample_needs_event_at_eval_start(self):
        sample = {"eval_start": 100, "events": [["e", 99]], "requests": [{"request_ts": 120, "truth_ts": [130]}]}
        self.assertTrue(check.sample_problems(sample))
        sample["events"].append(["r", 100])
        self.assertEqual(check.sample_problems(sample), [])

    def test_request_before_eval_start_is_a_sample_problem(self):
        sample = {"eval_start": 100, "events": [["r", 100]], "requests": [{"request_ts": 90, "truth_ts": [130]}]}
        self.assertTrue(check.sample_problems(sample))


class CurrentCodeTest(unittest.TestCase):
    def test_current_code_matches_baseline_and_keeps_time_order(self):
        result = _quiet(check.evaluate)
        baseline = check.json.loads(check.BASELINE.read_text(encoding="utf-8"))
        self.assertEqual(result["sample_sha256"], baseline["sample_sha256"])
        self.assertEqual(check.baseline_problems(baseline, result), [])
        self.assertEqual(check.problems_without_baseline(result), [])

    def test_same_code_gives_same_rankings_twice(self):
        self.assertEqual(_quiet(check.evaluate)["rankings"], _quiet(check.evaluate)["rankings"])

    def test_training_window_reaching_eval_start_is_caught(self):
        sample = json.loads(check.SAMPLE.read_text(encoding="utf-8"))
        sample["eval_start"] = sample["cutoff"] - 3600   # 학습 구간과 평가 구간이 겹치게 만든다
        sample["events"].append(["leak", sample["eval_start"], 1, sample["events"][0][3], 0,
                                 sample["events"][0][5], sample["events"][0][6]])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.json"
            path.write_text(json.dumps(sample), encoding="utf-8")
            result = _quiet(check.evaluate, path)
        self.assertTrue(any("평가 시작 시각" in p for p in check.problems_without_baseline(result)))

    def test_degraded_ranking_is_caught(self):
        check._import_team_code()
        from ml.rec_model import ranking_replay
        original = ranking_replay.ranked_items

        def reversed_order(*args, **kwargs):
            return list(reversed(original(*args, **kwargs)))

        with patch.object(ranking_replay, "ranked_items", reversed_order):
            result = _quiet(check.evaluate)
        baseline = check.json.loads(check.BASELINE.read_text(encoding="utf-8"))
        self.assertTrue(check.ranking_diffs(baseline["rankings"], result["rankings"]))


if __name__ == "__main__":
    unittest.main()
