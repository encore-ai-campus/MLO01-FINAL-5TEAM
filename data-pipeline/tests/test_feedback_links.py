import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'data06'))
from pyspark.sql import SparkSession
from feedback import link_feedback

SCHEMA='log_type string,log_id string,impression_id string,prediction_id string,replay_run_id string,source string,raw_session_id string'


def triplet(run=None,source='web',browser='browser',prediction_browser='prediction-browser'):
    return [('click','click','impression',None,run,source,browser),
            ('impression','impression',None,'prediction',run,source,browser),
            ('prediction','prediction',None,'prediction',run,source,prediction_browser)]


class FeedbackLinksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spark=(SparkSession.builder.master('local[2]').appName('feedback-links')
                   .config('spark.sql.session.timeZone','UTC').config('spark.sql.shuffle.partitions','2').getOrCreate())
        cls.spark.sparkContext.setLogLevel('ERROR')

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def links(self,rows):
        frame=self.spark.createDataFrame(rows,SCHEMA)
        self.assertNotIn('session_id',frame.columns)
        return link_feedback(frame).collect()

    def test_real_web_null_run_and_no_session_column_links(self):
        row,=self.links(triplet())
        self.assertEqual((row.matched_impression,row.matched_prediction_id),('impression','prediction'))

    def test_null_browser_is_null_safe(self):
        row,=self.links(triplet(browser=None))
        self.assertEqual((row.matched_impression,row.matched_prediction_id),('impression','prediction'))

    def test_same_ids_do_not_cross_replay_runs_or_sources(self):
        rows=self.links(triplet('a','replay')+triplet('b','replay')+triplet('a','web'))
        self.assertEqual(len(rows),3)
        self.assertTrue(all(r.matched_impression and r.matched_prediction_id for r in rows))

    def test_wrong_browser_cannot_link_exposure_or_click_owned_prediction(self):
        rows=triplet();rows[0]=('click','click','impression','prediction',None,'web','other-browser')
        row,=self.links(rows)
        self.assertIsNone(row.matched_impression)
        self.assertIsNone(row.matched_prediction_id)

    def test_prediction_must_match_run_and_source(self):
        rows=triplet('a');rows[2]=('prediction','prediction',None,'prediction','b','web','browser')
        row,=self.links(rows)
        self.assertEqual(row.matched_impression,'impression');self.assertIsNone(row.matched_prediction_id)
        rows[2]=('prediction','prediction',None,'prediction','a','loadtest','browser')
        row,=self.links(rows)
        self.assertIsNone(row.matched_prediction_id)


if __name__=='__main__':unittest.main()
