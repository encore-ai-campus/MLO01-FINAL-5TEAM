"""Copy a pinned canonical feedback snapshot; never delete or overwrite source."""
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile


def fingerprint(frame):
    from pyspark.sql import functions as F
    columns=sorted(frame.columns)
    encoded=F.to_json(F.struct(*(F.col(name) for name in columns)),{'ignoreNullFields':'false'})
    hashes=frame.select(F.sha2(encoded,256).alias('row_sha')).orderBy('row_sha')
    digest=sha256();rows=0
    for row in hashes.toLocalIterator():
        digest.update((row.row_sha+'\n').encode());rows+=1
    return {'rows':rows,'schema_sha256':sha256(frame.schema.json().encode()).hexdigest(),
            'row_sha256':digest.hexdigest()}


def migrate_snapshot(spark,source,version,target,receipt):
    from delta.tables import DeltaTable
    from pyspark.sql import functions as F
    if type(version) is not int or version<0 or str(source).rstrip('/')==str(target).rstrip('/'):
        raise ValueError('Pin a source version and use a separate destination')
    receipt=Path(receipt)
    if receipt.exists():
        prior=json.loads(receipt.read_text(encoding='utf8'))
        if (prior.get('source'),prior.get('source_version'),prior.get('target'))!=(str(source),version,str(target)):
            raise ValueError('Migration receipt belongs to different inputs')
    original=spark.read.format('delta').option('versionAsOf',version).load(str(source)).persist()
    try:
        required={'replay_run_id','log_id','log_type','source','event_time_utc','replay_time_utc','produced_at_utc'}
        if required-set(original.columns):
            raise ValueError('Canonical feedback required; normalize truly legacy schemas explicitly first')
        if original.where(F.col('log_id').isNull() | (F.length(F.trim('log_id'))==0)).take(1):
            raise ValueError('Feedback log identities must be present')
        if original.groupBy('replay_run_id','log_id').count().where('count>1').take(1):
            raise ValueError('Duplicate feedback identities in source snapshot')
        expected=fingerprint(original)
        existing=DeltaTable.isDeltaTable(spark,str(target))
        if not existing:
            origin=json.dumps({'source':str(source),'source_version':version,'migration':'bronze_feedback'},sort_keys=True)
            original.write.format('delta').mode('errorifexists').option('userMetadata',origin).save(str(target))
        latest=DeltaTable.forPath(spark,str(target)).history(1).first().version
        actual=fingerprint(spark.read.format('delta').option('versionAsOf',latest).load(str(target)))
        if actual!=expected:
            raise ValueError('Target is different or advanced; refuse overwrite or append')
        value={'source':str(source),'source_version':version,'target':str(target),'target_version':latest,
               'fingerprint':actual,'source_deleted':False,'target_table_name':'bronze_feedback'}
        if receipt.exists():
            prior=json.loads(receipt.read_text(encoding='utf8'))
            if prior!=value:raise ValueError('Stored migration receipt differs')
        else:
            receipt.parent.mkdir(parents=True,exist_ok=True)
            fd,temporary=tempfile.mkstemp(prefix='.migration-',suffix='.tmp',dir=receipt.parent)
            try:
                with os.fdopen(fd,'w',encoding='utf8') as f:
                    json.dump(value,f,sort_keys=True);f.flush();os.fsync(f.fileno())
                try:os.link(temporary,receipt)
                except FileExistsError:
                    if json.loads(receipt.read_text(encoding='utf8'))!=value:raise ValueError('Concurrent different migration receipt')
            finally:Path(temporary).unlink(missing_ok=True)
        return {**value,'existing_target_verified':existing}
    finally:original.unpersist()
