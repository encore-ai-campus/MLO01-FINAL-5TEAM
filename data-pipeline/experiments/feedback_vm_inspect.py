"""Reconcile contract-v2 logs through exposure.prediction_id."""
import json, sys
from pathlib import Path
from delta.tables import DeltaTable
from pyspark.sql import functions as F
from stream import spark_session
from feedback import link_feedback, write_feedback
from delta_contract import feedback_rows

run,phase=sys.argv[1:];root=Path('/state/feedback')/run
spark=spark_session('vm-feedback-inspect-'+phase)
try:
    frame=spark.read.format('delta').load(str(root/'feedback_raw'))
    expected=json.loads((root/'fixtures.json').read_text(encoding='utf-8'))
    rows=[r.asDict() for r in frame.collect()]
    keys=lambda rs:{(r.get('replay_run_id'),r['log_id']) for r in rs}
    assert len(rows)==len(keys(rows))==len(expected)==12 and keys(rows)==keys(expected)
    expected_by_key={(r.get('replay_run_id'),r['log_id']):r for r in expected}
    missing=0;new_fields=0
    for row in rows:
        for field in ('raw_session_id','session_id','event_time_utc','replay_time_utc','produced_at_utc','feature_as_of_utc'):
            missing+=row[field] is None
        if row['log_type']=='prediction':
            assert row['request_id'] is None and row['log_id']==row['prediction_id']
        elif row['log_type']=='impression':
            assert row['prediction_id'] and row['feature_read_at'] and row['interest7d_as_of_at']
            assert row['interest_day_revisions'].toPython()==expected_by_key[(row['replay_run_id'],row['log_id'])]['interest_day_revisions']
            new_fields+=1
    assert missing==0 and new_fields==4 and sum(r['user_id'] is not None for r in rows)>=3
    links=[r.asDict() for r in link_feedback(frame).collect()]
    assert len(links)==4 and all(r['matched_impression'] and r['matched_prediction_id'] for r in links)
    migrations=None
    if phase=='final':
        wire=spark.createDataFrame([(json.dumps(row),row['log_id'],0,i,0) for i,row in enumerate(expected)],
            'value string, key string, partition int, offset long, broker_ms long')
        old=feedback_rows(wire).drop('feature_read_at','interest_day_revisions','interest7d_as_of_at')
        migration=root/'migration-old-schema'
        old.limit(0).write.format('delta').save(str(migration))
        write_feedback(wire,migration)
        migrated=spark.read.format('delta').load(str(migration))
        assert migrated.count()==12 and migrated.where("log_type='impression' AND feature_read_at IS NOT NULL AND interest_day_revisions IS NOT NULL AND interest7d_as_of_at IS NOT NULL").count()==4
        rejected=0
        for changed in ({'request_id':'must-be-null'},{'log_id':'not-the-prediction-id'}):
            record={**next(r for r in expected if r['log_type']=='prediction'),**changed}
            bad=spark.createDataFrame([(json.dumps(record),record['log_id'],0,0,0)],wire.schema)
            try:write_feedback(bad,root/'invalid-must-not-write')
            except ValueError:rejected+=1
        assert rejected==2
        migrations={'old_schema_rows':12,'new_field_impressions':4,'invalid_prediction_shapes_rejected':2}
    result={'run_id':run,'phase':phase,'delta_rows':12,'distinct_keys':12,'missing_rows':0,'duplicate_rows':0,
        'required_field_nulls':missing,'linked_chains':len(links),'link_method':'click.impression_id -> exposure.log_id -> exposure.prediction_id -> prediction.prediction_id',
        'prediction_request_ids_null':True,'new_fields_preserved':new_fields,'logged_in_rows':sum(r['user_id'] is not None for r in rows),
        'source_counts':{r.source:r['count'] for r in frame.groupBy('source').count().collect()},
        'type_counts':{r.log_type:r['count'] for r in frame.groupBy('log_type').count().collect()},
        'null_replay_run_rows':sum(r['replay_run_id'] is None for r in rows),
        'delta_version':int(DeltaTable.forPath(spark,str(root/'feedback_raw')).history(1).first().version),
        'migration_and_negative_tests':migrations,'scope':'real Kafka/Spark/Delta; synthetic contract messages; no API calls'}
    (root/('verification-'+phase+'.json')).write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result),flush=True)
finally:spark.stop()
