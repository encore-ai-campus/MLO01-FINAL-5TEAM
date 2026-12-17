"""Actual local S3/Delta quality-to-training gate and December data correction."""
import json, os
from pathlib import Path
import boto3
from pyspark.sql import functions as F
from verify_tools import spark_session
from daily_quality_batch import soda_rows
from mlops.quality_publication import publish_audit, load_audit
from ml.retraining.steps import run_inputs, load_targets
from category_reference import correct_december_categories
from event_schema import legacy_event_columns

access_key = os.getenv('AWS_ACCESS_KEY_ID', '')
secret_key = os.getenv('AWS_SECRET_ACCESS_KEY', '')
if not access_key.strip() or not secret_key.strip():
    raise SystemExit('Set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY for the local S3Mock service.')

root=Path('/results'); spark=spark_session(root); spark.sparkContext.setLogLevel('ERROR')
spark.conf.set('spark.databricks.delta.snapshotPartitions','2')
s3 = boto3.client(
    's3',
    endpoint_url='http://data0304-s3:9090',
    aws_access_key_id=access_key,
    aws_secret_access_key=secret_key,
    region_name='us-east-1',
)
report={}
try:
    try: s3.create_bucket(Bucket='quality-local')
    except s3.exceptions.BucketAlreadyOwnedByYou: pass
    data=spark.sql("SELECT '2019-Nov.csv.gz:0' event_id,'2019-Nov.csv.gz' source,0L event_seq,timestamp'2019-11-17' event_time,'view' event_type,1L product_id,2L user_id")
    data.write.format('delta').save('/results/input')
    records=[]
    for case,frame in [('normal',data),('duplicate',data.union(data))]:
        checks=soda_rows(spark,frame,Path('/team/data-pipeline/data09/events_contract.yaml'))
        failures=[r for r in checks if r[3] not in ('pass','warning')]
        result=('violation' if failures else 'pass',len(checks),len(checks)-len(failures),len(failures),0.0,0,';'.join(r[0] for r in failures))
        run='local-'+case
        spec=dict(run_id=run,snapshot_id='snapshot-'+case,audit_attempt=1,delta_versions={'silver_behavior':0},current_version='rec-current',model='rec_model',mode='normal',cutoff_utc='2019-11-18T00:00:00Z',code_version='a'*40)
        published=publish_audit(spark,'/results/audit',s3,'quality-local',run,spec['snapshot_id'],case,1,result,delta_versions=spec['delta_versions'])
        publish_audit(spark,'/results/audit',s3,'quality-local',run,spec['snapshot_id'],case,1,result,delta_versions=spec['delta_versions'])
        loaded=load_audit(s3,'quality-local',spec)
        allowed=True
        try: run_inputs(spec,loaded,load_targets())
        except ValueError:
            allowed=False
        assert allowed==(case=='normal')
        count=spark.read.format('delta').load('/results/audit/quality/'+run+'/'+spec['snapshot_id']+'/1').count()
        assert count==1
        rejected=0
        for change in ({'delta_versions':{'action_table':1}}, {'delta_versions':{}}, {'snapshot_id':'nonexistent'}):
            try: load_audit(s3,'quality-local',{**spec,**change})
            except Exception: rejected+=1
        assert rejected==3
        records.append(dict(case=case,training_allowed=allowed,delta_rows=count,retry_identical=published==loaded,rejected_requests=rejected))
    report['quality']=records
    (root/'quality-verification.json').write_text(json.dumps(report,indent=2))
    raw=legacy_event_columns(spark.read.parquet('/samples/2019-Dec-sample.parquet')).cache()
    reference=spark.read.parquet('/reference/category-reference-oct-nov.parquet')
    fixed=correct_december_categories(raw,reference).cache()
    row=fixed.agg(F.count('*').alias('rows'),F.count_if(F.col('category_reference_known')).alias('known'),F.count_if(~F.col('category_reference_known')).alias('unknown')).first().asDict()
    assert row['rows']==raw.count()
    latest=reference.select('product_id',F.col('category_id').alias('expected_id'),F.col('category_code').alias('expected_code'))
    mismatch=fixed.join(latest,'product_id','left').where(~F.col('category_id').eqNullSafe(F.col('expected_id')) | ~F.col('category_code').eqNullSafe(F.col('expected_code'))).count()
    assert mismatch==0
    assert fixed.select('event_id').exceptAll(raw.select('event_id')).count()==0
    assert raw.select('event_id').exceptAll(fixed.select('event_id')).count()==0
    fixed.write.parquet('/results/december-corrected.parquet')
    report['december']={**row,'category_mismatches':mismatch,'event_ids_unchanged':True,'reference_only_oct_nov':True,'model_fitting':False}
    (root/'verification.json').write_text(json.dumps(report,indent=2))
    print('VERIFIED '+json.dumps(report),flush=True)
finally: spark.stop()
