import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'data06'))
from feedback_storage import ensure_exploration_column, feedback_table,pin_feedback_storage,ENVIRONMENT,TABLE_ENVIRONMENT
from checkpoint_paths import checkpoint_location


class FeedbackSchemaTests(unittest.TestCase):
    def setUp(self):
        self.spark = MagicMock()
        self.load = self.spark.read.format.return_value.load
        self.path = 's3a://test/run-a/bronze_feedback'

    @staticmethod
    def table(*, existing=True, nullable=True, kind='boolean'):
        table = MagicMock()
        table.schema.names = ['is_exploration'] if existing else []
        field = table.schema['is_exploration']
        field.nullable = nullable
        field.dataType.simpleString.return_value = kind
        return table

    def test_existing_exploration_column_requires_no_change(self):
        self.load.return_value = self.table()
        ensure_exploration_column(self.spark, self.path)
        self.load.assert_called_once_with(self.path)
        self.spark.sql.assert_not_called()

    def test_migrates_once_and_rechecks_before_consuming(self):
        self.load.side_effect = [self.table(existing=False), self.table(), self.table()]
        path = 's3a://test/a`b/run-a/feedback_raw'
        ensure_exploration_column(self.spark, path)
        ensure_exploration_column(self.spark, path)
        self.spark.sql.assert_called_once_with(
            'ALTER TABLE delta.`s3a://test/a``b/run-a/feedback_raw` ADD COLUMNS (`is_exploration` BOOLEAN)')

    def test_missing_column_after_migration_fails(self):
        self.load.return_value = self.table(existing=False)
        with self.assertRaisesRegex(ValueError, 'missing is_exploration'):
            ensure_exploration_column(self.spark, self.path)

    def test_incompatible_column_is_not_overwritten(self):
        for options in ({'nullable': False}, {'kind': 'string'}):
            with self.subTest(options=options):
                self.load.return_value = self.table(**options)
                with self.assertRaisesRegex(ValueError, 'nullable boolean'):
                    ensure_exploration_column(self.spark, self.path)
                self.spark.sql.assert_not_called()


class BronzeStorageTests(unittest.TestCase):
    def test_opt_in_maps_existing_writer_calls_to_bronze(self):
        with patch.dict(os.environ,{TABLE_ENVIRONMENT:'bronze_feedback',ENVIRONMENT:'s3a://test/bronze'}):
            self.assertEqual(feedback_table('/state/feedback/run-a','feedback_raw'),'s3a://test/bronze/run-a/bronze_feedback')
            self.assertEqual(feedback_table('/state/feedback/run-a','bronze_feedback'),'s3a://test/bronze/run-a/bronze_feedback')

    def test_legacy_default_is_preserved(self):
        with patch.dict(os.environ,{TABLE_ENVIRONMENT:'feedback_raw',ENVIRONMENT:''}):
            self.assertEqual(feedback_table('/state/feedback/run-a','feedback_raw'),Path('/state/feedback/run-a/feedback_raw'))

    def test_table_switch_rejected_for_existing_execution(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{TABLE_ENVIRONMENT:'feedback_raw',ENVIRONMENT:''}):
            root=Path(tmp)/'run-a';pin_feedback_storage(root,'topic')
            with patch.dict(os.environ,{TABLE_ENVIRONMENT:'bronze_feedback'}):
                with self.assertRaises(ValueError):pin_feedback_storage(root,'topic')

    def test_bronze_contract_retries_without_change(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{TABLE_ENVIRONMENT:'bronze_feedback',ENVIRONMENT:'s3a://test/bronze'}):
            root=Path(tmp)/'run-a';first=pin_feedback_storage(root,'topic')
            self.assertEqual(first['format_version'],2)
            self.assertEqual(first,pin_feedback_storage(root,'topic'))

    def test_inspection_does_not_create_bronze_contract(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{TABLE_ENVIRONMENT:'bronze_feedback',ENVIRONMENT:'s3a://test/bronze'}):
            root=Path(tmp)/'run-a';pin_feedback_storage(root,'topic',create=False)
            self.assertFalse(root.exists())

    def test_invalid_table_is_rejected(self):
        for name in ('logs','../bronze_feedback','', 'arbitrary'):
            with patch.dict(os.environ,{TABLE_ENVIRONMENT:name}):
                with self.assertRaises(ValueError):feedback_table('/state/feedback/run-a','feedback_raw')

    def test_object_checkpoint_is_separate_and_execution_scoped(self):
        with patch.dict(os.environ,{'DATA06_CHECKPOINT_ROOT':'s3a://test/checkpoints'}):
            self.assertEqual(checkpoint_location('/state/feedback/run-a','checkpoint',namespace='feedback'),
                             's3a://test/checkpoints/feedback/run-a/checkpoint')


if __name__=='__main__':unittest.main()
