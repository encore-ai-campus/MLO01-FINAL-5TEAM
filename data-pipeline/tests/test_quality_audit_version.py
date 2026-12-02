import json
import unittest
from unittest.mock import patch
from mlops.quality_publication import load_audit

class AuditVersionTest(unittest.TestCase):
    def test_version_match_and_mismatch(self):
        row={'run_id':'r','snapshot_id':'s','attempt':1,'delta_version':7}
        request={'run_id':'r','snapshot_id':'s','audit_attempt':1,'delta_version':7}
        with patch('mlops.quality_publication.object_bytes',return_value=(json.dumps(row).encode(),None)):
            self.assertEqual(load_audit(None,'bucket',request),row)
            mapped = {k:v for k,v in request.items() if k != 'delta_version'}
            self.assertEqual(load_audit(None,'bucket',{**mapped,'delta_versions':{'action_table':7}}),row)
            self.assertEqual(load_audit(None,'bucket',{**mapped,'delta_versions':{'behavior_clean':7,'feature_history':12}}),row)
            for versions in ({}, {'action_table':8}, {'one':7,'two':7}):
                with self.assertRaises(ValueError):
                    load_audit(None,'bucket',{**mapped,'delta_versions':versions})
            for version in (6,8):
                with self.assertRaises(ValueError):
                    load_audit(None,'bucket',{**request,'delta_version':version})
            del row['delta_version']
        with patch('mlops.quality_publication.object_bytes',return_value=(json.dumps(row).encode(),None)):
            with self.assertRaises(ValueError): load_audit(None,'bucket',request)

if __name__=='__main__': unittest.main()
