"""Isolated fallback batch: inspect by default; publish only with an explicit boundary receipt."""
import argparse,hashlib,json,os,re
import tempfile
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


def prepare_staged_files(target, receipt, build_body, verify_body):
    """Reuse a verified complete set, or rebuild a partial set from pinned inputs.

    Receipt is the last file installed. Each replacement is atomic; a process
    killed between replacements leaves a partial set that the next run rebuilds.
    Callers must serialize publication attempts for the same run and boundary.
    """
    target=Path(target)
    checksum_path=target.with_suffix(target.suffix+'.sha256')
    receipt_path=target.parent/'input-receipt.json'
    paths=(target,checksum_path,receipt_path)
    complete=all(p.is_file() for p in paths)
    if receipt_path.exists():
        try:
            saved=json.loads(receipt_path.read_text(encoding='utf8'))
        except json.JSONDecodeError:
            if complete:raise ValueError('Invalid complete staged receipt')
        else:
            if saved!=receipt:raise ValueError('Retry inputs changed')

    def checked(body,checksum):
        doc=verify_body(body)
        if doc['replay_run_id']!=receipt['run_id'] or doc['data_cutoff_at']!=receipt['boundary_time_utc']:
            raise ValueError('Staged list run/cutoff mismatch')
        if hashlib.sha256(body).hexdigest().encode('ascii')!=checksum:
            raise ValueError('Staged checksum mismatch')
        return doc

    if complete:
        body=target.read_bytes();checksum=checksum_path.read_bytes()
        checked(body,checksum)
        return body,checksum,True
    body=build_body()
    checksum=hashlib.sha256(body).hexdigest().encode('ascii')
    checked(body,checksum)
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.publication-',dir=target.parent) as directory:
        staged=Path(directory)
        payloads=(body,checksum,json.dumps(receipt,sort_keys=True).encode('utf8'))
        for path,payload in zip(paths,payloads):
            with (staged/path.name).open('wb') as handle:
                handle.write(payload);handle.flush();os.fsync(handle.fileno())
        for path in paths:
            os.replace(staged/path.name,path)
    return body,checksum,False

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
    p.add_argument('--preview',action='store_true',help='Validate pinned inputs and print paths without Spark or publication')
    p.add_argument('--run-id',default=os.getenv('DATA_PUBLICATION_RUN_ID') or os.getenv('RUN_ID'))
    p.add_argument('--work-root',type=Path,default=Path(os.getenv('DATA_PUBLICATION_WORK_ROOT',str(ROOT))))
    p.add_argument('--october-path',type=Path,default=Path(os.getenv('DATA_PUBLICATION_OCTOBER_PATH',str(OCTOBER))))
    p.add_argument('--cutoff',default='2019-11-02T00:00:00Z');p.add_argument('--delta-version',type=int);p.add_argument('--boundary-receipt',type=Path)
    args=p.parse_args()
    if args.publish and not args.execute:p.error('--publish requires --execute')
    if args.preview and args.execute:p.error('--preview cannot be combined with --execute')
    if args.run_id is not None and (not re.fullmatch(r'[a-z0-9-]{1,63}',args.run_id) or args.run_id=='current'):p.error('Run ID must be 1-63 lowercase letters, digits or hyphens; current is reserved')
    if args.execute or args.preview:
        if args.delta_version is None or not args.boundary_receipt:p.error('Pinned Delta version and verified boundary receipt required')
        if not args.run_id:p.error('--run-id or DATA_PUBLICATION_RUN_ID required')
        receipt=validate_receipt(json.loads(args.boundary_receipt.read_text(encoding='utf8')),args.run_id,args.cutoff,args.delta_version)
    work_root=args.work_root.resolve();october=args.october_path.resolve()
    if args.preview:
        print('PUBLISHER_BATCH_RESULT '+json.dumps({'mode':'preview','run_id':args.run_id,'work_root':str(work_root),'october_path':str(october),'staged_path':str(work_root/'staged'/args.run_id/args.cutoff.replace(':','')/'popular.json'),'fallback_prefix':'fallback/'+args.run_id+'/','delta_uri':receipt['delta_uri'],'delta_version':args.delta_version,'boundary_verified':True,'external_connections':0,'official_publication':False},sort_keys=True))
        return
    from stream import spark_session
    spark=spark_session('data01-fallback-batch')
    try:
        info={'mode':'inspect','official_publication':False,'spark_version':spark.version,'october_path':str(october),'october_sha256':sha(october),'october_rows':spark.read.parquet(str(october)).count()}
        assert info['october_sha256']==OCT_SHA and info['october_rows']==OCT_ROWS
        sample=spark.read.parquet(str(october)).limit(3).collect();assert len(sample)==3
        import boto3,botocore
        info['boto3']=boto3.__version__;info['botocore']=botocore.__version__
        client=s3_client(spark)
        response=client.get_object(Bucket='team5-shop-test',Key='fallback/base/manifest.json');response['Body'].close();info['base_manifest_http']=response['ResponseMetadata']['HTTPStatusCode']
        if args.self_test:info['self_test']=self_test(spark)
        if args.execute:
            from fallback_popularity import build,timestamp,json_bytes
            from publish_fallback_popularity import verify_list,publish
            target=work_root/'staged'/args.run_id/args.cutoff.replace(':','')/'popular.json';target.parent.mkdir(parents=True,exist_ok=True)
            def build_body():
                return json_bytes(build(spark,cutoff=timestamp(args.cutoff),processed_through=timestamp(args.cutoff),october=october,refined=receipt['delta_uri'],delta_version=args.delta_version,replay_run_id=args.run_id,strict_run_scope=True))
            raw,checksum,reused=prepare_staged_files(target,receipt,build_body,verify_list)
            info.update(mode='generated',staged_path=str(target),reused_complete_files=reused)
            if args.publish:
                info['publish_result']=publish(client,'team5-shop-test',raw,checksum);info['official_publication']=True
        print('PUBLISHER_BATCH_RESULT '+json.dumps(info,sort_keys=True))
    finally:spark.stop()

if __name__=='__main__':main()
