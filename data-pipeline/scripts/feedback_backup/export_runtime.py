"""Read-only export of pinned production Delta and MLflow artifact files."""
import hashlib,json,os,sys,time,urllib.request,urllib.parse
from pathlib import Path
from collections import deque
from pyspark.sql import SparkSession
from delta.tables import DeltaTable
from backup_restore import delta_snapshot,inventory,canonical

if not __debug__:
 raise RuntimeError('Backup integrity checks require Python without -O')
plan=json.loads(Path('/backup-code/plan.json').read_text());output=Path(plan['remote_output'])
names=[row['name'] for row in plan['delta']]
if len(set(names))!=len(names) or any(not name or not name.isascii() or not name.replace('_','').isalnum() for name in names):
 raise ValueError('Invalid or repeated table name')
assert not output.exists(),'Fresh export only'
output.mkdir(parents=True)
spark=(SparkSession.builder.master('local[1]').appName(plan['run']+'-readonly-export')
 .config('spark.sql.session.timeZone','UTC').config('spark.sql.shuffle.partitions','1')
 .config('spark.sql.ui.retainedExecutions','10').config('spark.ui.retainedJobs','20')
 .config('spark.ui.retainedStages','40').config('spark.sql.files.maxPartitionBytes','33554432')
 .config('spark.hadoop.parquet.block.size','16777216').config('spark.hadoop.parquet.enable.dictionary','false')
 .config('spark.sql.extensions','io.delta.sql.DeltaSparkSessionExtension')
 .config('spark.sql.catalog.spark_catalog','org.apache.spark.sql.delta.catalog.DeltaCatalog').getOrCreate())
spark.sparkContext.setLogLevel('WARN');jvm=spark._jvm;hc=spark._jsc.hadoopConfiguration();JPath=jvm.org.apache.hadoop.fs.Path
report={'run':plan['run'],'delta':[],'unavailable_delta':[],'mlflow':{},'source_writes':False}

def retry_read(operation):
 import time,urllib.error,http.client
 for attempt in range(4):
  try:
   return operation()
  except urllib.error.HTTPError as error:
   if error.code not in (408,429,500,502,503,504) or attempt==3: raise
  except (urllib.error.URLError,TimeoutError,ConnectionError,http.client.IncompleteRead):
   if attempt==3: raise
  print('Transient artifact read failed, retrying',attempt+1,file=sys.stderr,flush=True)
  time.sleep(2**attempt)
def get_json(uri):
 def read():
  with urllib.request.urlopen(uri,timeout=30) as response:return json.load(response)
 return retry_read(read)

def fs_path(uri):
 p=JPath(uri);return p,p.getFileSystem(hc)
def copy_remote(uri,target):
 p,fs=fs_path(uri);target.parent.mkdir(parents=True,exist_ok=True)
 local=jvm.org.apache.hadoop.fs.FileSystem.getLocal(hc)
 assert jvm.org.apache.hadoop.fs.FileUtil.copy(fs,p,local,JPath(str(target)),False,hc),'Remote file copy failed'

def row_hash(frame):
 # Fixed-size, sorted SHA-256 leaves. Spark can spill sorting to disk.
 from pyspark.sql import functions as F
 if frame.limit(10001).count()<=10000:
  rows=sorted(json.dumps(json.loads(x),sort_keys=True,ensure_ascii=False,separators=(',',':')) for x in frame.toJSON().toLocalIterator())
  digest=hashlib.sha256(frame.schema.json().encode())
  for value in rows:digest.update(b'\n'+value.encode())
  return {'rows':len(rows),'row_sha256':digest.hexdigest(),'schema_json':frame.schema.json()}
 leaves=frame.select(F.sha2(F.to_json(F.struct(*frame.columns),{'ignoreNullFields':'false'}),256).alias('h'))
 digest=hashlib.sha256(frame.schema.json().encode())
 n=0
 # Avoid pickling whole partitions into the driver's heap. Only local[1] uses
 # this ephemeral filesystem. Stream every leaf, including repeated values.
 import tempfile
 with tempfile.TemporaryDirectory(prefix='feedback-hashes-',dir='/tmp') as d:
  target=Path(d)/'sorted'
  leaves.repartitionByRange(32,'h').sortWithinPartitions('h').write.option('compression','none').text(target.as_uri())
  previous=b''
  for file in sorted(target.glob('part-*.txt')):
   with file.open('rb') as lines:
    for line in lines:
     value=bytes.fromhex(line.decode('ascii'))
     assert len(value)==32 and value>=previous
     digest.update(value);previous=value;n+=1
  assert n>10000
 return {'rows':n,'row_sha256':digest.hexdigest(),'schema_json':frame.schema.json()}

def safe_rel(value):
 assert value and not value.startswith('/') and '\\' not in value and '..' not in value.split('/')
 return value

try:
 for resource in sorted(plan['delta'],key=lambda r:r['name']!='bronze_feedback_service'):
  uri=resource['uri'];name=resource['name'];p,fs=fs_path(uri)
  try:
   if not fs.exists(JPath(uri+'/_delta_log')):
    report['unavailable_delta'].append({'name':name,'uri':uri,'reason':'Delta table not present'});continue
   version=int(DeltaTable.forPath(spark,uri).history(1).select('version').first()[0])
   source=spark.read.format('delta').option('versionAsOf',version).load(uri);count=source.count()
   feedback=name in ('feedback_raw','bronze_feedback','bronze_feedback_service')
   limit=plan['max_feedback_rows'] if feedback else plan['max_delta_rows']
   if count>limit:raise ValueError('Export scope exceeded: '+name)
   origin_version=version
   folder=output/'sources'/name
   materialized=feedback and (count>100000 or version>100)
   if materialized:
    from pyspark import StorageLevel
    source.persist(StorageLevel.DISK_ONLY)
   before=row_hash(source)
   assert before['rows']==count
   if materialized:
    import shutil
    if shutil.disk_usage(output).free < 5*1024**3:raise RuntimeError('Insufficient staging space')
    # coalesce cannot split a large source partition. Bound each writer independently.
    (source.repartition(48).write.format('delta').option('delta.enableDeletionVectors','false')
     .option('maxRecordsPerFile',50000).option('parquet.block.size',16777216)
     .option('parquet.enable.dictionary','false').mode('errorifexists').save(str(folder)))
    version=0
   else:
    folder.mkdir(parents=True)
    referenced=set()
    for n in range(version+1):
     relative=f'_delta_log/{n:020d}.json';copy_remote(uri+'/'+relative,folder/relative)
     for line in (folder/relative).read_text().splitlines():
      entry=json.loads(line)
      if 'add' in entry:
       added=entry['add'];assert not added.get('deletionVector'),'Materialize deletion-vector tables with a reviewed plan'
       referenced.add(safe_rel(urllib.parse.unquote(added['path'])))
    for relative in sorted(referenced):copy_remote(uri+'/'+relative,folder/relative)
   if materialized:source.unpersist(blocking=True)
   snap=delta_snapshot(folder,version);assert snap['rows']==count
   local=spark.read.format('delta').option('versionAsOf',version).load(str(folder));after=row_hash(local);assert before==after
   sources={r['source']:r['count'] for r in local.groupBy('source').count().collect()} if 'source' in source.columns else {}
   report['delta'].append({'name':name,'uri':uri,'version':version,'origin_version':origin_version,'rows':count,'table_id':snap['table_id'],'row_sha256':before['row_sha256'],'schema_json':before['schema_json'],'source_counts':sources,'export_path':str(folder),'files':inventory(folder),'original_and_export_equal':True})
   print('DELTA_EXPORTED '+json.dumps({'name':name,'version':version,'rows':count}),flush=True)
  except Exception as e:
   if not resource.get('optional'):raise
   report['unavailable_delta'].append({'name':name,'uri':uri,'reason':type(e).__name__+': '+str(e)[:500]})

 base='http://mlflow:5000';api=base+'/api/2.0/mlflow-artifacts/artifacts'
 def read_json(path):
  return get_json(base+path)
 def listing():
  pending=deque(['']);files={}
  while pending:
   path=pending.popleft();url=api+('?' + urllib.parse.urlencode({'path':path}) if path else '')
   data=get_json(url)
   for item in data.get('files',[]):
    child=item['path'];full=child if not path or child.startswith(path+'/') else path+'/'+child;safe_rel(full)
    if item.get('is_dir'):pending.append(full)
    else:files[full]=int(item.get('file_size',0))
   assert len(files)<5000 and len(pending)<1000
  return files
 expected={f['path']:int(f.get('file_size',0)) for f in plan['mlflow_files']};assert listing()==expected,'MLflow inventory changed before export'
 assert sum(expected.values())<=plan['max_artifact_bytes']
 artifacts=output/'sources/mlflow_artifacts';artifacts.mkdir(parents=True)
 files={}
 def read_file(path,destination=None):
  url=api+'/'+urllib.parse.quote(path,safe='/');digest=hashlib.sha256();size=0
  with urllib.request.urlopen(url,timeout=30) as response:
   stream=destination.open('xb') if destination else None
   try:
    while block:=response.read(1024*1024):
     size+=len(block);digest.update(block)
     if stream:stream.write(block)
    if stream:stream.flush();os.fsync(stream.fileno())
   finally:
    if stream:stream.close()
  return {'bytes':size,'sha256':digest.hexdigest()}
 def download(path,destination=None):
  import tempfile
  def attempt():
   if destination is None:return read_file(path)
   with tempfile.TemporaryDirectory(dir=destination.parent) as td:
    temp=Path(td)/'download'
    info=read_file(path,temp)
    if destination.exists():raise FileExistsError(destination)
    temp.rename(destination)
    return info
  return retry_read(attempt)
 for path,size in expected.items():
  target=artifacts/safe_rel(path);target.parent.mkdir(parents=True,exist_ok=True)
  first=download(path,target);second=download(path);assert first==second and first['bytes']==size
  files[path]=first
 assert listing()==expected and inventory(artifacts)==files
 report['mlflow']={'artifact_uri':'s3://team5-shop-test/rec/','file_count':len(files),'bytes':sum(x['bytes'] for x in files.values()),'files':files,'double_read_sha256_equal':True,'experiments':read_json('/api/2.0/mlflow/experiments/search?max_results=100'),'registered_models':read_json('/api/2.0/mlflow/registered-models/search?max_results=100')}
 report['passed']=True
 (output/'export-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
 print('EXPORT_VERIFIED '+json.dumps({'delta_tables':len(report['delta']),'mlflow_files':len(files),'output':str(output)}),flush=True)
finally:spark.stop()
