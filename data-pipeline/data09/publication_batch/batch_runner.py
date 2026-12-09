"""Isolated fallback batch: inspect by default; publish only with an explicit boundary receipt."""
import argparse,hashlib,json,os,re
from pathlib import Path
from datetime import datetime,timezone

ROOT=Path(__file__).resolve().parent
OCTOBER=ROOT/'inputs/2019-Oct.parquet'
OCT_SHA='661b839041abcbd79f2b152db5ccbbf23e6bd826e20f036b1cfb0809b8aa4b09'
OCT_ROWS=42448764

def validate_receipt(doc,run,cutoff,version):
    if doc['run_id']!=run or doc['boundary_time_utc']!=cutoff or type(doc['delta_version']) is not int or doc['delta_version']<0 or doc['delta_version']!=version:
        raise ValueError('Boundary receipt run/cutoff/version mismatch')
    expected=doc['end_offsets']
    if not isinstance(expected,dict) or not expected or any(type(x) is not int or x<0 for x in expected.values()):
        raise ValueError('Expected per-partition next offsets')
    for name in ['decision','redis','delta']:
        positions=doc['completed_offsets'][name]
        if any(type(positions.get(p)) is not int or positions[p]<v for p,v in expected.items()):
            raise ValueError('Boundary processing incomplete: '+name)
    if not doc.get('action_topic') or not doc.get('delta_uri'):
        raise ValueError('Pinned source topic and Delta URI required')
    return doc

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()

def s3_client(spark):
    import boto3
    c=spark.sparkContext._jsc.hadoopConfiguration()
    c.addResource(spark._jvm.org.apache.hadoop.fs.Path('/opt/hadoop/conf/core-site.xml'))
    def password(name):
        value=c.getPassword(name)
        if value is None:raise RuntimeError('Missing credential alias '+name)
        return ''.join(str(x) for x in value)
    return boto3.client('s3',endpoint_url=c.get('fs.s3a.endpoint'),aws_access_key_id=password('fs.s3a.access.key'),aws_secret_access_key=password('fs.s3a.secret.key'))

def self_test(spark):
    from pyspark.sql import functions as F
    import fallback_popularity as fallback
    from publish_fallback_popularity import verify_list
    cutoff='2019-11-02T00:00:00Z';run='publisher-smoke'
    receipt={'run_id':run,'boundary_time_utc':cutoff,'delta_version':0,'delta_uri':'test','action_topic':'test','end_offsets':{'0':4,'1':5},'completed_offsets':{n:{'0':4,'1':5} for n in ['decision','redis','delta']}}
    validate_receipt(receipt,run,cutoff,0)
    guards=0
    for mutated in [{**receipt,'run_id':'other'},{**receipt,'delta_version':1},{**receipt,'completed_offsets':{**receipt['completed_offsets'],'redis':{'0':3,'1':5}}}]:
        try:validate_receipt(mutated,run,cutoff,0)
        except ValueError:guards+=1
    assert guards==3
    import tempfile
    with tempfile.TemporaryDirectory(prefix='publisher-smoke-',dir=str(ROOT)) as t:
        t=Path(t)
        seed=spark.createDataFrame([('view','2019-10-31T00:00:00Z','1','999','2019-Oct.csv.gz',0,'7','test','brand',10.0)],'event_type string,event_time string,user_id string,product_id string,source_file string,source_row long,category_id string,category_code string,brand string,price double')
        seed.write.parquet(str(t/'oct'))
        rows=spark.createDataFrame([(run,'purchase','2019-11-01T12:00:00Z','2','111','passed','replay','2019-Nov.csv.gz',1,'7','test','brand',10.0),('different-run','purchase','2019-11-01T12:00:00Z','3','222','passed','replay','2019-Nov.csv.gz',2,'7','test','brand',20.0),(run,'purchase','2019-11-03T00:00:00Z','4','333','passed','replay','2019-Nov.csv.gz',3,'7','test','brand',30.0)],'replay_run_id string,event_type string,event_time_utc string,user_id string,product_id string,judge_result string,source string,source_file string,source_row long,category_id string,category_code string,brand string,price double').withColumn('event_time_utc',F.to_timestamp('event_time_utc'))
        rows.write.format('delta').save(str(t/'silver'))
        doc=fallback.build(spark,cutoff=fallback.timestamp(cutoff),processed_through=fallback.timestamp(cutoff),october=t/'oct',refined=str(t/'silver'),delta_version=0,replay_run_id=run,strict_run_scope=True)
        assert [r['product_id'] for r in doc['overall']]==['111'],doc
        raw=fallback.json_bytes(doc);assert verify_list(raw)['publish_request_id']=='daily'
        fallback.stage(doc,t/'popular.json')
        assert sha(t/'popular.json')==(t/'popular.json.sha256').read_text()
        first=(t/'popular.json').read_bytes();assert first==fallback.json_bytes(doc)
        rows.drop('replay_run_id').write.format('delta').save(str(t/'legacy-silver'))
        legacy=fallback.build(spark,cutoff=fallback.timestamp(cutoff),processed_through=fallback.timestamp(cutoff),october=t/'oct',refined=str(t/'legacy-silver'),delta_version=0,replay_run_id=run)
        assert {r['product_id'] for r in legacy['overall']}=={'111','222'}
        try:
            fallback.build(spark,cutoff=fallback.timestamp(cutoff),processed_through=fallback.timestamp(cutoff),october=t/'oct',refined=str(t/'legacy-silver'),delta_version=0,replay_run_id=run,strict_run_scope=True)
        except ValueError as exc:assert 'replay_run_id' in str(exc)
        else:raise AssertionError('Strict publication accepted an unscoped table')
    return {'boundary_guard_cases':4,'cross_run_and_future_excluded':True,'format2_and_staged_sha256':True,'legacy_single_run_compatible':True,'strict_missing_run_column_rejected':True,'formal_publication':False}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--self-test',action='store_true');p.add_argument('--execute',action='store_true');p.add_argument('--publish',action='store_true')
    p.add_argument('--run-id',default='rehearsal-20261210');p.add_argument('--cutoff',default='2019-11-02T00:00:00Z');p.add_argument('--delta-version',type=int);p.add_argument('--boundary-receipt',type=Path)
    args=p.parse_args()
    if args.publish and not args.execute:p.error('--publish requires --execute')
    if args.execute:
        if args.run_id!='rehearsal-20261210':p.error('This release is scoped to rehearsal-20261210')
        if args.delta_version is None or not args.boundary_receipt:p.error('Pinned Delta version and verified boundary receipt required')
        receipt=validate_receipt(json.loads(args.boundary_receipt.read_text()),args.run_id,args.cutoff,args.delta_version)
    from stream import spark_session
    spark=spark_session('data01-fallback-batch')
    try:
        info={'mode':'inspect','official_publication':False,'spark_version':spark.version,'october_path':str(OCTOBER),'october_sha256':sha(OCTOBER),'october_rows':spark.read.parquet(str(OCTOBER)).count()}
        assert info['october_sha256']==OCT_SHA and info['october_rows']==OCT_ROWS
        sample=spark.read.parquet(str(OCTOBER)).limit(3).collect();assert len(sample)==3
        import boto3,botocore
        info['boto3']=boto3.__version__;info['botocore']=botocore.__version__
        client=s3_client(spark)
        response=client.get_object(Bucket='team5-shop-test',Key='fallback/base/manifest.json');response['Body'].close();info['base_manifest_http']=response['ResponseMetadata']['HTTPStatusCode']
        if args.self_test:info['self_test']=self_test(spark)
        if args.execute:
            from fallback_popularity import build,timestamp,stage
            from publish_fallback_popularity import verify_list,publish
            target=ROOT/'staged'/args.run_id/args.cutoff.replace(':','')/'popular.json';target.parent.mkdir(parents=True,exist_ok=True)
            if not target.exists():
                doc=build(spark,cutoff=timestamp(args.cutoff),processed_through=timestamp(args.cutoff),october=OCTOBER,refined=receipt['delta_uri'],delta_version=args.delta_version,replay_run_id=args.run_id,strict_run_scope=True)
                stage(doc,target)
                (target.parent/'input-receipt.json').write_text(json.dumps(receipt,sort_keys=True))
            assert json.loads((target.parent/'input-receipt.json').read_text())==receipt,'Retry inputs changed'
            raw=target.read_bytes();doc=verify_list(raw);checksum=target.with_suffix('.json.sha256').read_bytes()
            assert doc['replay_run_id']==args.run_id and doc['data_cutoff_at']==args.cutoff
            assert hashlib.sha256(raw).hexdigest().encode()==checksum
            info.update(mode='generated',staged_path=str(target))
            if args.publish:
                info['publish_result']=publish(client,'team5-shop-test',raw,checksum);info['official_publication']=True
        print('PUBLISHER_BATCH_RESULT '+json.dumps(info,sort_keys=True))
    finally:spark.stop()

if __name__=='__main__':main()
