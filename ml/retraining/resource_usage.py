"""Read-only task memory evidence; never change a task result or reset counters."""

from datetime import datetime, timezone
from functools import wraps
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import sys
from time import perf_counter
from uuid import uuid4

try:
    import resource
except ImportError:
    resource = None

LOG = logging.getLogger(__name__)
STAGES = frozenset({'prepare', 'relations', 'train', 'compare', 'register', 'apply'})


def read_number(path):
    value = path.read_text().strip()
    if value == 'max':
        return None
    if not value.isdecimal():
        raise ValueError('Expected a nonnegative kernel memory counter')
    return int(value)


def cgroup_directory(cgroup, mountinfo):
    """Resolve this process's cgroup2 within its actual mount, not a host root."""
    membership = next((line[3:] for line in cgroup.splitlines() if line.startswith('0::')), None)
    if membership is None:
        return None
    member = PurePosixPath(membership)
    if not member.is_absolute() or '..' in member.parts:
        raise ValueError('Invalid process cgroup membership')
    for line in mountinfo.splitlines():
        before, separator, after = line.partition(' - ')
        if not separator or after.split()[0] != 'cgroup2':
            continue
        fields = before.split()
        decode = lambda value: re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), value)
        root, mount = PurePosixPath(decode(fields[3])), PurePosixPath(decode(fields[4]))
        if not root.is_absolute() or '..' in root.parts or not mount.is_absolute():
            continue
        if member.is_relative_to(root):
            return Path(str(mount)).joinpath(*member.relative_to(root).parts)
    return None


def snapshot():
    """Linux counters are lifetime peaks; missing counters remain explicitly null."""
    result = {'process_peak_rss_bytes': None, 'cgroup_peak_bytes': None,
              'cgroup_current_bytes': None, 'cgroup_limit_bytes': None,
              'oom_kill_count': None, 'errors': []}
    if sys.platform != 'linux':
        result['errors'].append('not_linux')
        return result
    if resource is not None:
        result['process_peak_rss_bytes'] = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)
    try:
        directory = cgroup_directory(Path('/proc/self/cgroup').read_text(),
                                     Path('/proc/self/mountinfo').read_text())
        if directory is None:
            result['errors'].append('cgroup_v2_unavailable')
            return result
        for name, field in (('memory.peak', 'cgroup_peak_bytes'), ('memory.current', 'cgroup_current_bytes'),
                            ('memory.max', 'cgroup_limit_bytes')):
            try:
                result[field] = read_number(directory / name)
            except (OSError, ValueError):
                result['errors'].append(name + '_unavailable')
        try:
            counts = dict(line.split() for line in (directory / 'memory.events').read_text().splitlines())
            value = counts['oom_kill']
            if not value.isdecimal():
                raise ValueError('Invalid OOM counter')
            result['oom_kill_count'] = int(value)
        except (OSError, ValueError, KeyError):
            result['errors'].append('oom_counter_unavailable')
    except (OSError, ValueError, IndexError):
        result['errors'].append('cgroup_scope_unresolved')
    return result


def task_metadata():
    # Called only while a task executes, never while a DAG is parsed.
    from airflow.sdk import get_current_context
    context = get_current_context()
    ti = context.get('ti') or context.get('task_instance')
    return {'airflow_run_id': context.get('run_id'), 'dag_id': getattr(ti, 'dag_id', None),
            'task_id': getattr(ti, 'task_id', None), 'attempt': getattr(ti, 'try_number', None),
            'hostname': os.environ.get('HOSTNAME'),
            'image_git_commit': os.environ.get('ML_TRAINING_GIT_COMMIT')}


def write_record(root, context, stage, record):
    run, model = context['run_id'], context['model']
    if (not isinstance(run, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', run)
            or model not in {'rec_model', 'conversion_model'} or stage not in STAGES):
        raise ValueError('Invalid ML resource record identity')
    root = Path(root)
    if not root.is_absolute():
        raise ValueError('Expected an absolute existing ML output root')
    folder = root / run / model / 'resources'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (stage + '-' + uuid4().hex + '.json')
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False, indent=2) + '\n')
    return path


def record_stage(stage):
    """Use the existing output root; missing observation must not alter publication."""
    if stage not in STAGES:
        raise ValueError('Unknown ML measurement stage')
    def decorate(function):
        @wraps(function)
        def measured(context, *args, **kwargs):
            root = os.environ.get('ML_RETRAINING_OUTPUT_ROOT')
            if not root:
                return function(context, *args, **kwargs)
            record = {'format': 'ml-task-memory-v1', 'model': context.get('model'),
                      'run_id': context.get('run_id'), 'replay_run_id': context.get('replay_run_id'),
                      'snapshot_id': context.get('snapshot_id'), 'code_version': context.get('code_version'),
                      'stage': stage, 'started_at_utc': datetime.now(timezone.utc).isoformat(),
                      'outcome': 'success', 'counter_scope': 'process_and_process_cgroup_lifetime',
                      'observation_errors': []}
            def observe(name, reader):
                try:
                    record[name] = reader()
                except Exception as exc:
                    record[name] = None
                    record['observation_errors'].append(name + ':' + type(exc).__name__)
            observe('metadata', task_metadata)
            observe('before', snapshot)
            started = perf_counter()
            try:
                return function(context, *args, **kwargs)
            except BaseException as exc:
                record.update(outcome='failed', exception_type=type(exc).__name__)
                raise
            finally:
                record['elapsed_seconds'] = perf_counter() - started
                record['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
                observe('after', snapshot)
                try:
                    write_record(root, context, stage, record)
                    LOG.info('ML_RESOURCE_RECORD %s', json.dumps(record, ensure_ascii=False, allow_nan=False))
                except Exception as exc:
                    LOG.warning('ML resource evidence was not saved (%s); task outcome is unchanged', type(exc).__name__)
        return measured
    return decorate
