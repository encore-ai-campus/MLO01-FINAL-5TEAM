"""Resolve Spark checkpoints without changing the existing NFS layout by default."""
import json
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

ENVIRONMENT = 'DATA06_CHECKPOINT_ROOT'


def _component(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', value) or value in ('.', '..'):
        raise ValueError('Invalid checkpoint path component')
    return value


def checkpoint_location(root, name, *, namespace='split'):
    root = Path(root)
    for component in (root.name, name, namespace):
        _component(component)
    configured = os.getenv(ENVIRONMENT, '').strip()
    if not configured:
        return root / name
    uri = urlsplit(configured)
    if uri.scheme == 'file':
        if uri.netloc not in ('', 'localhost') or uri.query or uri.fragment:
            raise ValueError('Use a local file URI without query or fragment')
        base = Path(url2pathname(uri.path))
    elif '://' in configured:
        if uri.scheme not in ('s3a', 's3', 'hdfs') or not uri.netloc or uri.username or uri.password or uri.query or uri.fragment:
            raise ValueError('Use a checkpoint filesystem URI without embedded credentials')
        if '..' in unquote(uri.path).split('/'):
            raise ValueError('Checkpoint root must not contain parent traversal')
        return '/'.join((configured.rstrip('/'), namespace, root.name, name))
    else:
        base = Path(configured)
    if not base.is_absolute():
        raise ValueError('Checkpoint root must be an absolute filesystem path or supported URI')
    return base / namespace / root.name / name


def checkpoint_child(location, name):
    _component(name)
    return location / name if isinstance(location, Path) else location.rstrip('/') + '/' + name


def _filesystem(spark, location):
    if spark is None:
        raise ValueError('A Spark Hadoop filesystem is required for remote checkpoints')
    path = spark.sparkContext._jvm.org.apache.hadoop.fs.Path(str(location))
    return path, path.getFileSystem(spark.sparkContext._jsc.hadoopConfiguration())


def checkpoint_exists(spark, location):
    if isinstance(location, Path):
        return location.exists()
    path, filesystem = _filesystem(spark, location)
    return bool(filesystem.exists(path))


def checkpoint_names(spark, location):
    if isinstance(location, Path):
        return [path.name for path in location.iterdir()]
    path, filesystem = _filesystem(spark, location)
    return [status.getPath().getName() for status in filesystem.listStatus(path)]


def checkpoint_text(spark, location):
    if isinstance(location, Path):
        return location.read_text(encoding='utf-8')
    path, filesystem = _filesystem(spark, location)
    stream = filesystem.open(path)
    try:
        return spark.sparkContext._jvm.org.apache.commons.io.IOUtils.toString(stream, 'UTF-8')
    finally:
        stream.close()


def selected_checkpoint(spark, root, name, *, namespace='split'):
    """Pin a run's location; changing an existing run to an empty path is unsafe."""
    root = Path(root)
    location = checkpoint_location(root, name, namespace=namespace)
    canonical = str(location.resolve()) if isinstance(location, Path) else location
    receipt = {'namespace': namespace, 'checkpoint': canonical}
    pinned = root / (name + '.location.json')
    if pinned.exists():
        if json.loads(pinned.read_text(encoding='utf-8')) != receipt:
            raise ValueError('Checkpoint location changed for this run; use a new run or explicitly migrate it')
        return location
    legacy = root / name
    if canonical != str(legacy.resolve()) and legacy.exists():
        raise ValueError('Existing legacy checkpoint would be bypassed; use a new run or explicitly migrate it')
    root.mkdir(parents=True, exist_ok=True)
    with pinned.open('x', encoding='utf-8') as output:
        json.dump(receipt, output, indent=2)
    print('DATA06_CHECKPOINT ' + json.dumps({'run_id': root.name, **receipt}), flush=True)
    return location
