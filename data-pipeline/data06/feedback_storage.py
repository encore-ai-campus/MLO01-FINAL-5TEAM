"""Pin a feedback writer's Delta output without changing the default NFS layout."""
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import unquote,urlsplit
ENVIRONMENT='DATA06_FEEDBACK_DELTA_URI'
FEEDBACK_TABLES = frozenset({'feedback_raw', 'logs'})
TABLE_ENVIRONMENT='DATA06_FEEDBACK_TABLE_NAME'


def selected_table_name():
    name=os.getenv(TABLE_ENVIRONMENT,'feedback_raw').strip()
    if name not in ('feedback_raw','bronze_feedback'):
        raise ValueError('Feedback table must be feedback_raw or bronze_feedback')
    return name


def feedback_table_names():
    """Include the new deletion target only for an explicitly selected new writer."""
    return FEEDBACK_TABLES | {'bronze_feedback'} if selected_table_name()=='bronze_feedback' else FEEDBACK_TABLES


def feedback_table(root,name,base=None):
    if name not in FEEDBACK_TABLES | {'bronze_feedback'}:
        raise ValueError('Unsupported feedback table')
    if name=='feedback_raw':name=selected_table_name()
    root=Path(root)
    if not re.fullmatch(r'[a-z0-9-]+',root.name):
        raise ValueError('Invalid feedback execution ID')
    configured=(os.getenv(ENVIRONMENT,'') if base is None else base).strip()
    if not configured:
        return root/name
    uri=urlsplit(configured)
    if (uri.scheme!='s3a' or not uri.netloc or uri.username or uri.password or uri.query or uri.fragment
            or '\\' in configured or any(p in ('.','..') for p in unquote(uri.path).split('/'))):
        raise ValueError('Use an s3a base URI without credentials/query/parent paths')
    return configured.rstrip('/')+'/'+root.name+'/'+name


def ensure_exploration_column(spark, path):
    """Upgrade an existing single-writer table before the collector reads an idle stream."""
    def read_schema():
        return spark.read.format('delta').load(str(path)).schema

    schema = read_schema()
    if 'is_exploration' not in schema.names:
        quoted = str(path).replace('`', '``')
        spark.sql(f"ALTER TABLE delta.`{quoted}` ADD COLUMNS (`is_exploration` BOOLEAN)")
        schema = read_schema()
    if 'is_exploration' not in schema.names:
        raise ValueError('Feedback schema is missing is_exploration after migration')
    field = schema['is_exploration']
    if not field.nullable or field.dataType.simpleString() != 'boolean':
        raise ValueError('Expected nullable boolean is_exploration')


def pin_feedback_storage(root,topic,*,create=True):
    root=Path(root)
    canonical=selected_table_name()
    value={'format_version':1,'topic':topic,'tables':{name:str(feedback_table(root,name)) for name in ('feedback_raw','logs')}}
    if canonical=='bronze_feedback':
        value.update(format_version=2,canonical_table=canonical)
    file=root/'feedback-storage-contract.json'
    if file.exists():
        if json.loads(file.read_text(encoding='utf-8'))!=value:
            raise ValueError('Feedback topic/storage changed; use a new execution ID and checkpoint')
        return value
    # Inspect must never pin a possibly mistyped topic or create a run directory.
    if not create:
        return value
    if canonical != 'bronze_feedback' and (root/'bronze_feedback'/'_delta_log').exists():
        raise ValueError('Existing bronze feedback requires explicit table selection')
    if (os.getenv(ENVIRONMENT,'').strip() or canonical=='bronze_feedback') and any((root/name/'_delta_log').exists() for name in ('feedback_raw','logs')):
        raise ValueError('Legacy feedback data exists; explicitly migrate or start a new execution')
    root.mkdir(parents=True,exist_ok=True)
    # Publish only a complete, flushed file. An atomic hard link also preserves
    # exclusive creation: a concurrent writer cannot replace another contract.
    fd,temporary=tempfile.mkstemp(prefix='.feedback-storage-',suffix='.tmp',dir=root)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(value,f,sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(temporary,file)
        except FileExistsError:
            if json.loads(file.read_text(encoding='utf-8'))!=value:
                raise ValueError('Feedback topic/storage changed; use a new execution ID and checkpoint')
    finally:
        Path(temporary).unlink(missing_ok=True)
    return value
