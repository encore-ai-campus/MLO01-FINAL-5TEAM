import json
import unittest
from unittest.mock import patch
from mlops.quality_publication import load_audit,checked_versions
class AuditVersionTest(unittest.TestCase):
 def test_complete_table_map_contract(self):
  versions={'silver_behavior':7,'gold_session_feature':12}
  row={'run_id':'r','snapshot_id':'s','attempt':1,'delta_versions':versions}
  request={'run_id':'r','snapshot_id':'s','audit_attempt':1,'delta_versions':versions}
  with patch('mlops.quality_publication.object_bytes',return_value=(json.dumps(row).encode(),None)):
   self.assertEqual(load_audit(None,'bucket',request),row)
   for bad in ({},{'silver_behavior':7},{**versions,'new':0},{**versions,'silver_behavior':8},{**versions,'silver_behavior':True},{**versions,'silver_behavior':7.0}):
    with self.assertRaises(ValueError):load_audit(None,'bucket',{**request,'delta_versions':bad})
  for bad in ({},{'x':True},{'x':1.0},{'x':-1},{'':0}):
   with self.assertRaises(ValueError):checked_versions(bad)
if __name__=='__main__':unittest.main()
