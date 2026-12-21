"""Regression tests for team5-ci #25: tooling changes must not select images."""
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks
import detect_changes

RULES = detect_changes.load_rules()
TOOLS = [
    '.claude/settings.json', '.codex/hooks.json', '.github/CODEOWNERS',
    '.github/workflows/harness-mark.yml', '.github/workflows/harness-scope.yml',
    'harness/min-harness-version.txt', 'harness/ml_quality/baseline.json',
    'harness/ml_quality/sample.json',
]
for folder in ('data-pipeline', 'infra', 'libs', 'ml', 'mlops', 'scripts',
               'web/cartsite', 'web/recommendation_api', 'web/store'):
    TOOLS.extend([f'{folder}/ruff.toml', f'harness/baselines/{folder.replace("/", "__")}.json'])


class HarnessSelection(unittest.TestCase):
    def test_tools_only(self):
        for path in TOOLS:
            with self.subTest(path=path):
                plan = detect_changes.plan([path], RULES)
                self.assertFalse(plan['review_required'])
                self.assertEqual(plan['ci'], dict(checks=['harness'], builds={}, validate_manifests=[]))
                self.assertEqual(plan['cd_candidates'], dict(images={}, manifests=[]))

    def test_service_change_keeps_its_targets(self):
        source = ['web/store/views.py']
        actual = detect_changes.plan(TOOLS + source, RULES)
        expected = detect_changes.plan(source, RULES)
        self.assertEqual(actual['ci']['builds'], {'frontend': 'web'})
        self.assertEqual(actual['cd_candidates'], expected['cd_candidates'])

    def test_unknown_still_blocks_publication(self):
        for path in ('harness/unreviewed.py', '.github/workflows/deploy.yml',
                     'other/ruff.toml', 'harness/baselines/new.json'):
            with self.subTest(path=path):
                plan = detect_changes.plan(TOOLS + [path, 'web/store/views.py'], RULES)
                self.assertEqual(plan['unmapped'], [path])
                self.assertTrue(plan['review_required'])
                self.assertEqual(plan['cd_candidates'], dict(images={}, manifests=[]))

    def test_invalid_ruff_config(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'ruff.toml'
            path.write_text('[broken', encoding='utf8')
            with self.assertRaises(tomllib.TOMLDecodeError):
                checks.validate_files([str(path)])
