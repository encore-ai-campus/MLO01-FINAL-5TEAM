import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'data09'))
from daily_quality_batch import summarize_checks,check_row
class QualitySummaryTests(unittest.TestCase):
 def test_multiple_missing_summary_is_independent_of_order(self):
  rows=[check_row('z_missing',None,'required','missing_check'),check_row('a_missing',None,'required','missing_check'),check_row('ok',1,'positive','pass')]
  first=summarize_checks(rows,1,100)
  second=summarize_checks(list(reversed(rows)),2,200)
  self.assertEqual(first[:4],second[:4]);self.assertEqual(first[-1],second[-1])
  self.assertEqual(first[-1],'a_missing:missing_check; z_missing:missing_check')
  self.assertEqual(rows[0][0],'z_missing')
 def test_warning_only_passes_and_empty_scan_blocks(self):
  self.assertEqual(summarize_checks([check_row('warn',1,'zero','warning','warning')],1,100)[0],'pass')
  self.assertEqual(summarize_checks([],1,100)[0],'missing_check')
if __name__=='__main__':unittest.main()
