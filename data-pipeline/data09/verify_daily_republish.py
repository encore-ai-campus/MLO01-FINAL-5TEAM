"""Run the actual daily batch, force publication failure, rerun the same attempt."""
import json,sys,os
from pathlib import Path
from unittest.mock import patch
from hashlib import sha256
import boto3,yaml
from pyspark.sql import functions as F
from verify_tools import spark_session
from event_schema import legacy_event_columns
import daily_quality_batch as batch
from mlops.quality_publication import audit_key

out=Path('/results');spark=spark_session(out);spark.conf.set('spark.databricks.delta.snapshotPartitions','2');spark.sparkContext.setLogLevel('ERROR')
raw=legacy_event_columns(spark.read.parquet('/samples/2019-Nov-sample.parquet'))
day=raw.where((F.col('event_time')>=F.lit('2019-11-17').cast('timestamp'))&(F.col('event_time')<F.lit('2019-11-18').cast('timestamp')))
count=day.count();day.write.format('delta').save('/results/day')
day.orderBy('event_time','source','event_seq').limit(128).write.format('delta').save('/results/missing-input')
contract=Path('/team/data-pipeline/data09/events_contract.yaml')
definition=yaml.safe_load(contract.read_text());definition['checks']=[]
(out/'missing.yaml').write_text(yaml.safe_dump(definition))
spark.stop()
s3=boto3.client('s3');bucket=os.environ['MODEL_BUCKET'];s3.create_bucket(Bucket=bucket)
limits=out/'limits.json';limits.write_text(json.dumps({k:{'max':v,'severity':'warning'} for k,v in dict(category_id_null_rate=.01,category_code_null_rate=.4,brand_null_rate=.3,price_null_rate=.01,zero_price_rate=.01,session_p99_seconds=3600).items()}))
base=['daily_quality_batch','--delta-version','0','--day','2019-11-17','--attempt','1','--limits',str(limits),'--publish-bucket',bucket,'--publication-root','/results/audits']
summaries=[];summarize=batch.summarize_checks;scan=batch.soda_rows

def invoke(run,input_path,contract_path,reverse=False,fail=False):
    args=base+['--input',input_path,'--run-id',run,'--snapshot-id',run+'-snapshot','--output','/results/'+run,'--contract',str(contract_path)]
    # The production main creates/owns Spark; preconfigure only its local test snapshot partition count.
    s=spark_session(out);s.conf.set('spark.databricks.delta.snapshotPartitions','2');s.sparkContext.setLogLevel('ERROR')
    def summary(rows,elapsed,memory):
        value=summarize(rows,elapsed,memory);summaries.append(value);return value
    def rows(*a,**kw):
        result=scan(*a,**kw);return list(reversed(result)) if reverse else result
    with patch.object(sys,'argv',args),patch.object(batch,'summarize_checks',side_effect=summary),patch.object(batch,'soda_rows',side_effect=rows),patch('boto3.client',return_value=s3):
        if fail:
            with patch.object(s3,'put_object',side_effect=TimeoutError('injected S3 outage after Delta audit commit')):
                try:batch.main()
                except TimeoutError:return 'publication_failed'
                raise AssertionError('S3 failure was not reached')
        return batch.main()

assert invoke('missing-retry','/results/missing-input',out/'missing.yaml',fail=True)=='publication_failed'
print('FIRST_PUBLICATION_FAILED_AS_EXPECTED',flush=True)
assert invoke('missing-retry','/results/missing-input',out/'missing.yaml',reverse=True)==1
assert summaries[0][-1]==summaries[1][-1]
assert invoke('daily-real-example','/results/day',contract)==0
print('ACTUAL_DAILY_BATCH_COMPLETED',flush=True)
records={}
for run in ('missing-retry','daily-real-example'):
    key=audit_key(run,run+'-snapshot',1)+'.json'
    body=s3.get_object(Bucket=bucket,Key=key)['Body'].read()
    (out/(run+'-audit.json')).write_bytes(body)
    record=json.loads(body);assert record['delta_versions']=={'silver_behavior':0}
    records[run]=dict(s3_key=key,sha256=sha256(body).hexdigest(),status=record['status'],attempt=record['attempt'],delta_versions=record['delta_versions'])
assert records['missing-retry']['status']!='pass'
spark=spark_session(out);spark.conf.set('spark.databricks.delta.snapshotPartitions','2');spark.sparkContext.setLogLevel('ERROR')
try:
    count_audit=spark.read.format('delta').load('/results/audits/'+audit_key('missing-retry','missing-retry-snapshot',1)).count()
    assert count_audit==1
    report=dict(actual_batch_entrypoint=True,input_sample='common November hash-user 2% sample',utc_day='2019-11-17',actual_day_rows=count,failure_input_rows=128,missing_summary=summaries[0][-1],summary_stable_after_reversed_scan=True,same_attempt=1,delta_audit_rows=count_audit,records=records,airflow_execution='excluded; owned by infra')
    (out/'verification.json').write_text(json.dumps(report,indent=2));print('REPUBLISH_VERIFIED '+json.dumps(report),flush=True)
finally:spark.stop()
