import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))
from checkpoint_paths import (ENVIRONMENT, checkpoint_location, checkpoint_child,
    checkpoint_exists, checkpoint_names, checkpoint_text, selected_checkpoint)


class CheckpointPathsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.root = self.base / 'split' / 'run-a'
        self.environment = patch.dict(os.environ, {ENVIRONMENT: ''})
        self.environment.start(); self.addCleanup(self.environment.stop)

    def test_unset_preserves_all_legacy_locations(self):
        for name in ('decision-spark-checkpoint','delta-checkpoint','redis-checkpoint','redis-recovery-generation'):
            self.assertEqual(checkpoint_location(self.root,name),self.root/name)
        self.assertEqual(checkpoint_location(self.base/'feedback/run-a','checkpoint',namespace='feedback'),
                         self.base/'feedback/run-a/checkpoint')

    def test_explicit_existing_nfs_root_keeps_the_same_location(self):
        os.environ[ENVIRONMENT]=str(self.base)
        self.assertEqual(checkpoint_location(self.root,'delta-checkpoint'),self.root/'delta-checkpoint')

    def test_configured_root_isolates_runs_stages_and_feedback(self):
        base=self.base/'checkpoints';os.environ[ENVIRONMENT]=str(base)
        locations={str(checkpoint_location(root,name,namespace=namespace)) for root,name,namespace in (
            (self.root,'delta-checkpoint','split'),(self.root,'decision-spark-checkpoint','split'),
            (self.base/'split/run-b','delta-checkpoint','split'),(self.root,'checkpoint','feedback'),
            (self.root,'checkpoint','legacy'))}
        self.assertEqual(len(locations),5)

    def test_file_uri_is_a_local_path_and_not_a_uri_named_directory(self):
        os.environ[ENVIRONMENT]=(self.base/'configured').as_uri()
        self.assertEqual(checkpoint_location(self.root,'delta-checkpoint'),self.base/'configured/split/run-a/delta-checkpoint')

    def test_remote_uri_preserves_scheme(self):
        os.environ[ENVIRONMENT]='s3a://test-bucket/checkpoints/'
        value=checkpoint_location(self.root,'delta-checkpoint')
        self.assertEqual(value,'s3a://test-bucket/checkpoints/split/run-a/delta-checkpoint')
        with self.assertRaisesRegex(ValueError,'Spark Hadoop'):
            checkpoint_exists(None,value)

    def test_bad_roots_and_embedded_credentials_are_rejected(self):
        for value in ('relative/path','https://bucket/path','s3a://user:secret@bucket/path',
                      's3a://bucket/path?secret=x','s3a://bucket/path#fragment','s3a://bucket/a/../b'):
            with self.subTest(value=value):
                os.environ[ENVIRONMENT]=value
                with self.assertRaises(ValueError):checkpoint_location(self.root,'delta-checkpoint')

    def test_bad_path_components_are_rejected(self):
        for name in ('../delta','a/b','..',''):
            with self.subTest(name=name),self.assertRaises(ValueError):checkpoint_location(self.root,name)

    def test_selection_is_pinned_and_repeated_selection_is_identical(self):
        first=selected_checkpoint(None,self.root,'delta-checkpoint')
        self.assertEqual(selected_checkpoint(None,self.root,'delta-checkpoint'),first)
        os.environ[ENVIRONMENT]=str(self.base/'different')
        with self.assertRaisesRegex(ValueError,'location changed'):selected_checkpoint(None,self.root,'delta-checkpoint')

    def test_legacy_checkpoint_cannot_be_silently_bypassed(self):
        (self.root/'delta-checkpoint/commits').mkdir(parents=True)
        os.environ[ENVIRONMENT]=str(self.base/'different')
        with self.assertRaisesRegex(ValueError,'legacy checkpoint would be bypassed'):
            selected_checkpoint(None,self.root,'delta-checkpoint')
        self.assertFalse((self.root/'delta-checkpoint.location.json').exists())

    def test_existing_nfs_layout_can_be_explicitly_selected(self):
        (self.root/'delta-checkpoint/commits').mkdir(parents=True)
        os.environ[ENVIRONMENT]=str(self.base)
        self.assertEqual(selected_checkpoint(None,self.root,'delta-checkpoint'),self.root/'delta-checkpoint')

    def test_local_checkpoint_read_helpers_use_utf8(self):
        directory=self.base/'commits';directory.mkdir();(directory/'0').write_text('확인',encoding='utf-8')
        self.assertTrue(checkpoint_exists(None,directory))
        self.assertEqual(checkpoint_names(None,directory),['0'])
        self.assertEqual(checkpoint_text(None,checkpoint_child(directory,'0')),'확인')


if __name__=='__main__':unittest.main(verbosity=2)
