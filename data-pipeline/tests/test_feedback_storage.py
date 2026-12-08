import os,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'data06'))
from feedback_storage import feedback_table,pin_feedback_storage,ENVIRONMENT
class FeedbackStorageTests(unittest.TestCase):
 def test_default_legacy_path(self):
  self.assertEqual(feedback_table(Path('/state/feedback/run-a'),'feedback_raw',base=''),Path('/state/feedback/run-a/feedback_raw'))
 def test_s3_path_preserves_scheme(self):
  self.assertEqual(feedback_table('/state/feedback/run-a','feedback_raw',base='s3a://bucket/silver/'), 's3a://bucket/silver/run-a/feedback_raw')
 def test_unsafe_uri(self):
  for value in ['s3a://a/b/../c','s3a://u:p@a/root','s3a://a/root?secret=x','file:///tmp/a','s3a://a/%2e%2e/x']:
   with self.subTest(value=value),self.assertRaises(ValueError):feedback_table('/state/feedback/run-a','logs',base=value)
 def test_contract_repeat_and_change_rejected(self):
  with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{ENVIRONMENT:'s3a://bucket/feedback'}):
   root=Path(tmp)/'run-a';a=pin_feedback_storage(root,'topic-a');self.assertEqual(a,pin_feedback_storage(root,'topic-a'))
   with self.assertRaises(ValueError):pin_feedback_storage(root,'topic-b')
   with patch.dict(os.environ,{ENVIRONMENT:'s3a://bucket/other'}),self.assertRaises(ValueError):pin_feedback_storage(root,'topic-a')
 def test_existing_legacy_data_blocks_implicit_move(self):
  with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{ENVIRONMENT:'s3a://bucket/feedback'}):
   root=Path(tmp)/'run-a';(root/'feedback_raw/_delta_log').mkdir(parents=True)
   with self.assertRaises(ValueError):pin_feedback_storage(root,'topic-a')
 def test_unknown_table_and_bad_run(self):
  with self.assertRaises(ValueError):feedback_table('/state/feedback/run-a','arbitrary',base='')
  with self.assertRaises(ValueError):feedback_table('/state/feedback/../','logs',base='s3a://b/a')
if __name__=='__main__':unittest.main()
