"""Rebuild only data02 from pinned team inputs; no Redis/model/prediction work."""
import json,sys,time,unittest
from pathlib import Path
from types import SimpleNamespace
from stream import spark_session
from session_outcomes import build

run=sys.argv[1];root=Path('/state/solo168')/run
parent=Path('/state/split/vm6h-e6c181079555')
report={'run_id':run,'complete':False,'redis_modified':False,'models_modified':False,'phase':'unit-tests'}
def save():(root/'progress.json').write_text(json.dumps(report,indent=2,default=str),encoding='utf-8')
save()
with (root/'unit-tests.log').open('w',encoding='utf-8') as log:
    tests=unittest.TextTestRunner(stream=log,verbosity=2).run(
        unittest.defaultTestLoader.discover('/opt/data06/tests',pattern='test_done_02510.py'))
report['unit_tests']={'run':tests.testsRun,'failures':len(tests.failures),'errors':len(tests.errors)}
assert tests.wasSuccessful()
report['phase']='pinned-session-rebuild';save()
spark=spark_session('solo-data02-'+run)
try:
    t=time.monotonic()
    args=SimpleNamespace(completion=str(parent/'processing-complete.json'),start='2019-11-17T12:00:00Z',
        raw_delta=str(parent/'behavior_raw'),clean_delta=str(parent/'silver_behavior'),
        seed_delta=str(parent/'bootstrap_history'),seed_version=0,output=str(root/'outcomes'),
        baseline='/state/done02510/vmdone-c08cc9f157/runtime-outcomes/sessions',partitions=2)
    result=build(spark,args)
    assert result['sessions_rows']==5157 and result['passed_events']==50754
    assert result['baseline_comparison']['unexpected_row_differences']==0
    assert sorted((row['label_status'],str(row['purchased']),row['count']) for row in result['session_counts'])==sorted([
        ('confirmed','True',1022),('confirmed','False',3700),('open_at_end','None',435)])
    # Include first-purchase metadata too; the normal baseline comparison omits it.
    actual=spark.read.parquet(str(root/'outcomes/sessions'))
    before=spark.read.parquet(args.baseline)
    columns=actual.columns
    full_diff=actual.select(*columns).exceptAll(before.select(*columns)).count()
    full_diff+=before.select(*columns).exceptAll(actual.select(*columns)).count()
    assert full_diff==0,full_diff
    report.update(complete=True,phase='complete',session_job=result,full_column_differences=0,
                  elapsed_seconds=round(time.monotonic()-t,3),source_tables_modified=False,
                  existing_handoff_files_modified=False)
    save()
finally:spark.stop()
print(json.dumps(report,default=str),flush=True)
