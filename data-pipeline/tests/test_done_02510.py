"""Data02 common-visit and completion guards; data10 prediction tests stay separate."""
import sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_ROOT), str(_ROOT / 'data-pipeline'), str(_ROOT / 'data-pipeline/data06')]
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from completion_guard import completion_document, publish_completion, require_coverage, require_versions

from reco.visit_outcomes import ordered_visits, visit_result

UTC = timezone.utc
START = datetime(2019, 10, 31, 23, 55, tzinfo=UTC)


def event(seconds, kind='view', row=0, user='7'):
    return SimpleNamespace(event_id=f'oct.csv.gz:{row}', sequence=row, user_id=user,
                           time=START + timedelta(seconds=seconds), event_type=kind)


class CommonVisitPolicyTests(unittest.TestCase):
    def test_exact_30_minutes_remains_same_and_one_second_more_splits(self):
        visits = list(ordered_visits([event(0,row=0),event(1800,row=1),event(3601,row=2)],START,START+timedelta(days=1)))
        self.assertEqual([v.visit_id for v in visits],['oct.csv.gz:0','oct.csv.gz:2'])
        self.assertEqual([len(v.events) for v in visits],[2,1])

    def test_month_boundary_same_second_repeat_and_first_purchase(self):
        actions=[event(0,row=0),event(300,row=1),event(300,'cart',2),event(301,'purchase',3),event(302,'purchase',4)]
        visits=list(ordered_visits(actions,START,START+timedelta(days=1)))
        self.assertEqual(len(visits),1)
        result=visit_result(visits[0],'run',START+timedelta(days=1))
        self.assertEqual(result['first_purchase_at_utc'],START+timedelta(seconds=301))
        self.assertEqual(result['event_count'],5)
        self.assertTrue(result['purchased'])

    def test_unfinished_purchase_visit_has_no_target(self):
        visit,=list(ordered_visits([event(0,row=0),event(1,'purchase',1)],START,START+timedelta(seconds=2)))
        result=visit_result(visit,'run',START+timedelta(seconds=2))
        self.assertIsNone(result['purchased'])
        self.assertIsNone(result['first_purchase_at_utc'])
        self.assertIsNone(result['confirmed_at_utc'])

    def test_order_and_cutoff_are_enforced(self):
        with self.assertRaises(ValueError):
            list(ordered_visits([event(0,row=0),event(0,row=0)],START,START+timedelta(days=1)))
        visits=list(ordered_visits([event(0,row=0),event(1,row=1)],START,START+timedelta(seconds=1)))
        self.assertEqual(visits[0].events[-1].event_id,'oct.csv.gz:0')

    def test_completion_must_be_strictly_after_confirmation(self):
        visit, = list(ordered_visits([event(0)], START, START+timedelta(days=1)))
        boundary = visit.deadline+timedelta(seconds=1)
        self.assertIsNone(visit_result(visit,'run',boundary)['purchased'])
        result = visit_result(visit,'run',boundary+timedelta(microseconds=1))
        self.assertFalse(result['purchased'])
        self.assertIsNone(result['first_purchase_at_utc'])

    def test_users_do_not_share_a_visit_at_the_same_time(self):
        visits = list(ordered_visits([event(0,row=0,user='7'),event(0,row=1,user='8')],
                                    START,START+timedelta(days=1)))
        self.assertEqual([v.visit_id for v in visits], ['oct.csv.gz:0','oct.csv.gz:1'])


class CompletionGuardTests(unittest.TestCase):
    def test_lag_gap_or_duplicate_never_publishes(self):
        boundary={'0':[0,3]}
        good=[{'partition':0,'rows':3,'distinct_offsets':3,'minimum':0,'maximum':2}]
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/'complete.json'
            for bad in ([{**good[0],'rows':2,'distinct_offsets':2,'maximum':1}],
                        [{**good[0],'rows':2,'distinct_offsets':2}],
                        [{**good[0],'rows':4}], [good[0],good[0]]):
                with self.subTest(bad=bad),self.assertRaises(ValueError):
                    publish_completion(output,{'source_end_offsets':boundary},good,bad)
                self.assertFalse(output.exists())
            doc={'source_end_offsets':boundary,'complete_before_utc':'2019-11-01T00:00:00Z'}
            first=publish_completion(output,doc,good,good)
            self.assertEqual(publish_completion(output,doc,good,good),first)

    def test_version_bool_float_negative_and_empty_are_rejected(self):
        for value in ({},{'silver_behavior':True},{'silver_behavior':1.0},{'silver_behavior':-1}):
            with self.subTest(value=value),self.assertRaises(ValueError):require_versions(value)
        self.assertEqual(require_versions({'silver_behavior':0}),{'silver_behavior':0})

    def test_not_drained_cannot_be_a_completion_document(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'pending.json'
            path.write_text(json.dumps({'all_stages_drained':False}),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'NOT_COMPLETE'):completion_document(path)


if __name__ == '__main__':unittest.main()
