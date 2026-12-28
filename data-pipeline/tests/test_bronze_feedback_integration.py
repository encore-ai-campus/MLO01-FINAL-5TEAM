import os,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from importlib.util import find_spec
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'data06'))
from feedback_storage import feedback_table_names,FEEDBACK_TABLES

class SelectedTables(unittest.TestCase):
 def test_legacy_and_new_deletion_targets(self):
  with patch.dict(os.environ,{'DATA06_FEEDBACK_TABLE_NAME':'feedback_raw'}):
   self.assertEqual(feedback_table_names(),FEEDBACK_TABLES)
  with patch.dict(os.environ,{'DATA06_FEEDBACK_TABLE_NAME':'bronze_feedback'}):
   self.assertEqual(feedback_table_names(),FEEDBACK_TABLES|{'bronze_feedback'})

@unittest.skipUnless(find_spec('pyspark') and find_spec('delta'),'Spark and Delta required')
class BronzeDeletion(unittest.TestCase):
 def setUp(self):
  from pyspark.sql import SparkSession
  from web_analysis import purge_confirmed_withdrawals
  s=(SparkSession.builder.master('local[1]').appName('bronze-feedback-withdrawal')
     .config('spark.sql.session.timeZone','UTC').config('spark.ui.enabled','false')
     .config('spark.sql.shuffle.partitions','1').config('spark.databricks.delta.snapshotPartitions','1')
     .config('spark.sql.extensions','io.delta.sql.DeltaSparkSessionExtension')
     .config('spark.sql.catalog.spark_catalog','org.apache.spark.sql.delta.catalog.DeltaCatalog').getOrCreate())
  self.addCleanup(s.stop);s.sparkContext.setLogLevel('ERROR')
  self.s=s

 def test_only_confirmed_web_rows_are_deleted(self):
  from web_analysis import purge_confirmed_withdrawals
  s=self.s
  with tempfile.TemporaryDirectory() as tmp:
   p=tmp+'/bronze_feedback'
   s.createDataFrame([('web','web-5','delete'),('replay','web-5','replay'),('web','web-7','other')],'source string,user_id string,log_id string').write.format('delta').save(p)
   ex=s.createDataFrame([('web-5',)],'event_user_id string')
   with patch.dict(os.environ,{'DATA06_FEEDBACK_TABLE_NAME':'feedback_raw'}):
    with self.assertRaises(ValueError):purge_confirmed_withdrawals(s,p,['web-5'],ex)
   with patch.dict(os.environ,{'DATA06_FEEDBACK_TABLE_NAME':'bronze_feedback'}):
    for _ in range(2):purge_confirmed_withdrawals(s,p,['web-5'],ex)
   self.assertCountEqual([r.log_id for r in s.read.format('delta').load(p).select('log_id').collect()],['replay','other'])

 def test_feedback_offset_precedence(self):
   from refined import configured_start_offsets
   import json
   with patch.dict(os.environ,{'DATA06_STARTING_OFFSETS_JSON':'{"feedback":{"0":13,"1":21}}'}):
    self.assertEqual(json.loads(configured_start_offsets('feedback','earliest')),{'feedback':{'0':13,'1':21}})
    self.assertEqual(configured_start_offsets('feedback','latest'),'latest')
    with self.assertRaises(ValueError):configured_start_offsets('other','earliest')
 def test_pinned_snapshot_retry(self):
  s=self.s
  with tempfile.TemporaryDirectory() as tmp:
   from migrate_feedback import migrate_snapshot
   original=tmp+'/feedback_raw'
   fields='replay_run_id string,log_id string,log_type string,source string,event_time_utc string,replay_time_utc string,produced_at_utc string'
   s.createDataFrame([('run','a','click','web','t','t','t')],fields).write.format('delta').save(original)
   dest=tmp+'/other/bronze_feedback'
   receipt=tmp+'/receipt.json'
   self.assertFalse(migrate_snapshot(s,original,0,dest,receipt)['existing_target_verified'])
   s.createDataFrame([('run','b','click','web','t','t','t')],fields).write.format('delta').mode('append').save(original)
   self.assertTrue(migrate_snapshot(s,original,0,dest,receipt)['existing_target_verified'])
   self.assertEqual(s.read.format('delta').load(dest).count(),1)
   with self.assertRaises(ValueError):migrate_snapshot(s,original,1,dest,receipt)
