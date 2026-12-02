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
            for version in (6,8):
                with self.assertRaises(ValueError):
                    load_audit(None,'bucket',{**request,'delta_version':version})
            del row['delta_version']
        with patch('mlops.quality_publication.object_bytes',return_value=(json.dumps(row).encode(),None)):
            with self.assertRaises(ValueError): load_audit(None,'bucket',request)

if __name__=='__main__': unittest.main()
