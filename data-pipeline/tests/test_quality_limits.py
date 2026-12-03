import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data09'))
from quality_summary import load_distribution_limits


class QualityLimitsTests(unittest.TestCase):
    def test_versioned_proposal_matches_the_measured_profile(self):
        limits = load_distribution_limits()
        self.assertEqual({name: rule['max'] for name, rule in limits.items()}, {
            'category_id_null_rate': .01, 'category_code_null_rate': .40,
            'brand_null_rate': .30, 'price_null_rate': .01,
            'zero_price_rate': .01, 'session_p99_seconds': 3600})
        self.assertTrue(all(rule['severity'] == 'warning' for rule in limits.values()))

    def test_missing_replaced_and_invalid_rules_block_configuration(self):
        base = load_distribution_limits()
        missing = {k: v for k, v in base.items() if k != 'brand_null_rate'}
        cases = [missing, {**missing, 'replacement': base['brand_null_rate']}]
        for value in (True, -1, 1.1, float('nan'), float('inf'), '0.3'):
            cases.append({**base, 'brand_null_rate': {'max': value, 'severity': 'warning'}})
        cases.append({**base, 'brand_null_rate': {'max': .3, 'severity': 'ignore'}})
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'limits.json'
            for case in cases:
                with self.subTest(case=case):
                    path.write_text(json.dumps(case), encoding='utf-8')
                    with self.assertRaises(ValueError):
                        load_distribution_limits(path)

    def test_reviewed_override_accepts_block_level(self):
        limits = load_distribution_limits()
        limits['brand_null_rate'] = {'max': .2, 'severity': 'block'}
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'limits.json'
            path.write_text(json.dumps(limits), encoding='utf-8')
            self.assertEqual(load_distribution_limits(path), limits)


if __name__ == '__main__':
    unittest.main()
