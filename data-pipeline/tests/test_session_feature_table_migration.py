import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from migrate_session_feature import files_manifest, migrate, snapshots
from session_feature_tables import (
    GOLD_TABLE, LEGACY_TABLE, ensure_gold_ready, migrated_versions, pinned_versions,
)


class SessionFeatureMigrationTests(unittest.TestCase):
    def source(self, root):
        table = Path(root) / LEGACY_TABLE
        logs = table / '_delta_log'; logs.mkdir(parents=True)
        (table / 'first.parquet').write_bytes(b'old retained file')
        (table / 'second.parquet').write_bytes(b'new active file')
        schema = json.dumps({'type': 'struct', 'fields': []})
        commits = [
            [{'metaData': {'schemaString': schema, 'id': 'unchanged-table-id'}}],
            [{'add': {'path': 'first.parquet', 'stats': json.dumps({'numRecords': 2})}}],
            [{'remove': {'path': 'first.parquet'}},
             {'add': {'path': 'second.parquet', 'stats': json.dumps({'numRecords': 3})}}],
        ]
        for version, actions in enumerate(commits):
            (logs / f'{version:020d}.json').write_text(
                '\n'.join(json.dumps(row) for row in actions), encoding='utf-8')
        return table

    def test_copy_preserves_history_files_versions_and_source(self):
        with TemporaryDirectory() as root:
            source = self.source(root); before = files_manifest(source)
            target = Path(root) / 'new' / GOLD_TABLE
            result = migrate(source, target, writers_stopped=True)
            self.assertEqual([v['rows'] for v in result['versions']], [0, 2, 3])
            self.assertEqual(files_manifest(source), before)
            self.assertEqual(files_manifest(target), before)
            self.assertEqual(snapshots(source), snapshots(target))
            self.assertEqual(result['delta_versions'], {GOLD_TABLE: 2})
            self.assertTrue(migrate(source, target, writers_stopped=True)['already_migrated'])

    def test_refuses_active_source_and_existing_different_target(self):
        with TemporaryDirectory() as root:
            source = self.source(root); target = Path(root) / GOLD_TABLE
            with self.assertRaises(ValueError):
                migrate(source, target)
            target.mkdir(); (target / 'different').write_text('keep')
            with self.assertRaises(ValueError):
                migrate(source, target, writers_stopped=True)
            self.assertEqual((target / 'different').read_text(), 'keep')

    def test_interrupted_copy_never_activates_target_or_changes_source(self):
        with TemporaryDirectory() as root:
            source = self.source(root); before = files_manifest(source)
            target = Path(root) / GOLD_TABLE
            with patch('migrate_session_feature.shutil.copytree', side_effect=OSError('injected')):
                with self.assertRaises(OSError):
                    migrate(source, target, writers_stopped=True)
            self.assertFalse(target.exists())
            self.assertEqual(files_manifest(source), before)

    def test_missing_history_or_referenced_file_fails_closed(self):
        with TemporaryDirectory() as root:
            source = self.source(root)
            (source / 'first.parquet').unlink()
            with self.assertRaisesRegex(ValueError, 'missing'):
                snapshots(source)
        with TemporaryDirectory() as root:
            source = self.source(root)
            (source / '_delta_log' / f'{1:020d}.json').unlink()
            with self.assertRaisesRegex(ValueError, 'contiguous'):
                snapshots(source)

    def test_legacy_writer_guard_requires_migration(self):
        with self.assertRaisesRegex(ValueError, 'migrate'):
            ensure_gold_ready(lambda name: name == LEGACY_TABLE)
        ensure_gold_ready(lambda name: name in {LEGACY_TABLE, GOLD_TABLE})
        ensure_gold_ready(lambda name: False)

    def test_version_translation_is_explicit_and_rejects_ambiguous_values(self):
        self.assertEqual(migrated_versions({LEGACY_TABLE: 4, 'silver_behavior': 6}),
                         {GOLD_TABLE: 4, 'silver_behavior': 6})
        for value in [True, 4.0, -1, '4']:
            with self.assertRaises(ValueError):
                pinned_versions(value)
        with self.assertRaises(ValueError):
            migrated_versions({LEGACY_TABLE: 4, GOLD_TABLE: 4})

    def test_data_map_is_accepted_by_unmodified_ml_gate(self):
        from ml.retraining.steps import delta_versions, load_targets, run_inputs
        versions = pinned_versions(12, {'silver_behavior': 15})
        spec = {'model': 'rec_model', 'mode': 'demo', 'run_id': 'gold-contract-check',
                'snapshot_id': 'test-only-no-training', 'sample_version': 'contract-fixture',
                'current_version': 'not-a-serving-version', 'code_version': 'a' * 40,
                'cutoff_utc': '2019-11-18T00:00:00Z',
                'previous_cutoff_utc': '2019-11-17T18:00:00Z', 'delta_versions': versions}
        audit = {'run_id': spec['run_id'], 'snapshot_id': spec['snapshot_id'], 'status': 'pass',
                 'downstream_allowed': True, 'evaluated_checks': 1, 'passed_checks': 1,
                 'failed_checks': 0, 'delta_versions': versions}
        self.assertEqual(delta_versions(spec), versions)
        self.assertEqual(run_inputs(spec, audit, load_targets())['delta_versions'], versions)
        for invalid in [{LEGACY_TABLE: 12, 'silver_behavior': 15},
                        {GOLD_TABLE: 13, 'silver_behavior': 15},
                        {'silver_behavior': 15}, {**versions, 'extra': 0}]:
            with self.assertRaises(ValueError):
                run_inputs({**spec, 'delta_versions': invalid}, audit, load_targets())


if __name__ == '__main__':
    unittest.main()
