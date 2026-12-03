import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'experiments'))
from compare_trigger_results import compare, markdown


def evidence():
    one = {'decisions': [{'event_id': str(n), 'judge_result': 'passed'} for n in range(3)],
           'timings': [{'event_id': str(n), 'kafka_to_redis_ms': n * 1000} for n in range(3)],
           'report': {'latency': {'kafka_to_redis': {'p95_ms': 1900, 'p99_ms': 1980}}, 'targets': {}, 'integrity': {}}}
    return {label: copy.deepcopy(one) for label in ('asap', '500ms', '1s')}


class TriggerComparisonTests(unittest.TestCase):
    def test_same_events_have_same_common_population(self):
        result = compare(evidence())
        self.assertEqual(result['common_passed_events'], 3)
        self.assertEqual(result['conditions']['asap']['common_cohort_p95_ms'], 1900)

    def test_late_event_is_exposed_and_not_hidden_as_missing(self):
        cases = evidence()
        cases['500ms']['decisions'][2]['judge_result'] = 'late'
        cases['500ms']['decisions'][1]['session_id'] = 'different-visit'
        cases['500ms']['timings'].pop()
        result = compare(cases)
        self.assertEqual(result['common_passed_events'], 2)
        self.assertEqual(result['common_comparable_events'], 1)
        self.assertEqual(result['conditions']['500ms']['decision_counts']['late'], 1)
        self.assertEqual(len(result['conditions']['500ms']['decision_differences_from_asap']), 2)
        self.assertIn('늦음', markdown(result))

    def test_missing_input_or_duplicate_evidence_is_rejected(self):
        for mutation in ('missing', 'duplicate'):
            cases = evidence()
            if mutation == 'missing': cases['1s']['decisions'].pop()
            else: cases['1s']['decisions'].append(cases['1s']['decisions'][0])
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):compare(cases)

    def test_timing_cannot_silently_drop_a_passed_event(self):
        cases = evidence();cases['asap']['timings'].pop()
        with self.assertRaises(ValueError):compare(cases)

    def test_no_common_passed_events_is_unmeasured_not_zero(self):
        cases = evidence()
        for label in cases:
            cases[label]['decisions'] = [{'event_id': str(n), 'judge_result': 'late'} for n in range(3)]
            cases[label]['timings'] = []
        result = compare(cases)
        self.assertIsNone(result['conditions']['asap']['common_cohort_p95_ms'])


if __name__ == '__main__':unittest.main()
