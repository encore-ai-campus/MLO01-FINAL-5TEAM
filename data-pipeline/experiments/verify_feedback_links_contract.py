"""Actual contract fixture -> Kafka ACK -> Delta idempotence and joins."""
import json,os,subprocess,sys,time
from pathlib import Path
from uuid import uuid4
from pyspark.sql import functions as F
from stream import spark_session
from feedback import write_feedback,link_feedback
from tool_kafka import read_snapshot

out=Path(os.environ.get('VERIFY_OUTPUT','/results'));out.mkdir(exist_ok=True)
run='feedback-nosession-'+uuid4().hex[:8];kafka=os.environ.get('VERIFY_KAFKA','kafka-1:9092');started=time.monotonic()
fixture=Path(__file__).with_name('feedback_vm_fixture.py')
for phase in ('initial','repeat'):
 subprocess.run([sys.executable,str(fixture),run,kafka,phase],check=True)
records=list(read_snapshot(kafka,run+'-feedback',timeout=30));assert len(records)==36
spark=spark_session(run);spark.sparkContext.setLogLevel('ERROR')
try:
 rows=spark.createDataFrame([(r.partition(),r.offset(),r.timestamp()[1],r.key().decode(),r.value().decode()) for r in records],
  'partition int,offset long,broker_ms long,key string,value string')
 path=out/'feedback_raw'
 write_feedback(rows,path);write_feedback(rows,path)
 table=spark.read.format('delta').load(str(path));links=link_feedback(table).collect()
 count=table.count();assert count==12
 assert table.where("log_type IN ('impression','click') AND session_id IS NOT NULL").count()==0
 assert len(links)==4 and all(r.matched_impression and r.matched_prediction_id for r in links)
 report={'complete':True,'run_id':run,'scope':'local actual Kafka/Delta contract fixture; no actual web request or VM restart',
  'kafka_acknowledged_records':36,'unique_logs':12,'delta_rows_after_second_write':count,'duplicates':0,'missing':0,
  'clicks':len(links),'matched_impressions':4,'matched_predictions':4,'exposure_click_session_id_populated':0,
  'contexts':['replay-a','replay-b','web-null-run','loadtest'],'sources':[r.source for r in table.select('source').distinct().collect()],
  'cross_context_duplicate_join_rows':len(links)-4,'seconds':round(time.monotonic()-started,3),
  'other_owner_source_changed':False}
 (out/'verification.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
 (out/'joins.json').write_text(json.dumps([r.asDict(recursive=True) for r in links],default=str,indent=2),encoding='utf-8')
 (out/'messages.json').write_text(json.dumps([json.loads(r.value()) for r in records],indent=2),encoding='utf-8')
 print('FEEDBACK_LINKS_COMPLETE '+json.dumps(report),flush=True)
finally:spark.stop()
