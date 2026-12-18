import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_recommendation_metrics import demo_fixture, ASOF
from bandit_counts import aggregate

class BanditTests(unittest.TestCase):
    def setUp(self):
        self.rows=demo_fixture()
        for row in self.rows:
            row['is_exploration']=row['position']==1
    def calc(self,rows,slot=1):
        return aggregate(rows,run='r',model='m',position=slot,cutoff=ASOF)[0]['items']
    def test_linked(self):
        self.assertEqual(self.calc(self.rows),{'101':[1,1],'104':[1,1]})
    def test_redelivery(self):
        self.assertEqual(self.calc(self.rows*2),self.calc(self.rows[::-1]))
    def test_missing_exploration(self):
        for row in self.rows:row.pop('is_exploration')
        self.assertEqual(self.calc(self.rows,1),{})
        self.assertEqual(self.calc(self.rows,None),{})
        self.rows[0]['is_exploration']=True
        self.assertEqual(self.calc(self.rows,None),{'101':[1,0]})
        self.rows[5]['is_exploration']=True
        self.assertEqual(self.calc(self.rows,None),{'101':[1,1]})
    def test_unmarked_click_is_not_counted(self):
        for flag in (None,False,'true',1):
            self.rows[5]['is_exploration']=flag
            self.assertEqual(self.calc(self.rows)['101'],[1,0])
    def test_fallback(self):
        self.rows[0]['is_fallback']=True
        self.assertEqual(self.calc(self.rows),{'104':[1,1]})
    def test_mismatch(self):
        for field,value in [('position',2),('request_id','b'),('product_id','0'),('raw_session_id','new'),('replay_run_id','other'),('source','loadtest'),('rec_model_version','wrong'),('replay_time_utc',ASOF)]:
            click={**self.rows[5],field:value}
            self.assertEqual(self.calc([self.rows[0],click]),{'101':[1,0]},field)
    def test_double_click(self):
        self.assertEqual(self.calc(self.rows+[{**self.rows[5],'log_id':'again'}]),self.calc(self.rows))
    def test_conflict(self):
        with self.assertRaises(ValueError):
            self.calc(self.rows+[{**self.rows[0],'product_id':'0'}])
    def test_disallow_slot_zero(self):
        with self.assertRaises(ValueError):
            self.calc(self.rows,0)
if __name__=='__main__':unittest.main()
