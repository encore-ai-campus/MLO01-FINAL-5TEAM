"""Close one drained UTC replay day using the pinned data09 programs."""
import argparse
from datetime import date, datetime, time, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from completion_guard import completion_document, require_coverage, utc
from boundary_coverage import MODE, verify_sparse_coverage


STATE = Path('/state')
APP = Path('/opt/data09')
SPARK = ['/opt/spark/bin/spark-submit', '--master', 'local[2]', '--driver-memory', '3g']


def state_path(value):
    path = Path(value)
    if not path.is_absolute() or not path.resolve().is_relative_to(STATE):
        raise ValueError(f'Expected a path under {STATE}: {value}')
    return path


def inputs():
    run = os.environ['RUN_ID']
    day = date.fromisoformat(os.environ['UTC_DAY'])
    revision = int(os.environ.get('REVISION', '1'))
    attempt = int(os.environ.get('ATTEMPT', '1'))
    if (not re.fullmatch('[a-z0-9-]+', run) or day.isoformat() != os.environ['UTC_DAY']
            or day < date(2019, 11, 1) or min(attempt, revision) < 1):
        raise ValueError('Invalid replay ID, UTC replay day, attempt, or revision')
    completion = completion_document(state_path(os.environ['COMPLETION_FILE']))
    cutoff = datetime.combine(day + timedelta(days=1), time.min, timezone.utc)
    processed = utc(completion['complete_before_utc'])
    boundary_id = os.getenv('BOUNDARY_ID')
    if boundary_id and (completion.get('boundary_id') != boundary_id or processed != cutoff):
        raise ValueError('The pinned evidence belongs to another replay boundary')
    if (completion['replay_run_id'] != run or processed < cutoff
            or completion.get('coverage_checked') is not True):
        raise ValueError('Expected the verified completion for this run through the end of the UTC day')
    if completion.get('coverage_mode') == MODE:
        verify_sparse_coverage(completion, completion['source_end_offsets'])
    elif 'coverage_mode' in completion:
        raise ValueError('Unknown completion coverage mode')
    else:
        for key in ('raw_coverage', 'clean_coverage'):
            require_coverage(completion['source_end_offsets'], completion[key])
    version = completion['delta_versions']['silver_behavior']
    october = os.environ['OCTOBER_PARQUET']
    october_uri = urlsplit(october)
    if not (october_uri.scheme == 's3a' and october_uri.netloc):
        state_path(october)
    silver = os.environ['DATA06_SILVER_DELTA_URI'].rstrip('/')
    silver_uri = urlsplit(silver)
    if silver_uri.scheme != 's3a' or not silver_uri.netloc:
        raise ValueError('Expected an s3a:// Silver root')
    frozen = dict(run=run, day=day.isoformat(), revision=revision, cutoff=cutoff.isoformat(),
                  processed=processed.isoformat(), boundary=completion['source_end_offsets'],
                  version=version, silver=f'{silver}/{run}/silver_behavior', october=october)
    return frozen, attempt


def pin(path, document):
    if path.exists():
        if json.loads(path.read_text()) != document:
            raise ValueError(f'This revision is already bound to different inputs or destination: {path}')
        return
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as staged:
        json.dump(document, staged, sort_keys=True)
    try:
        os.link(staged.name, path)
    except FileExistsError:
        if json.loads(path.read_text()) != document:
            raise ValueError(f'This path is already bound to different inputs: {path}')
    finally:
        Path(staged.name).unlink()


def require_pass(report, job, attempt):
    data = json.loads(report.read_text())
    expected = dict(run_id=job['run'], utc_day=job['day'], input=job['silver'],
                    delta_version=job['version'], attempt=attempt, downstream_allowed=True)
    if any(data.get(key) != value for key, value in expected.items()):
        raise ValueError(f'Quality gate did not pass for this attempt and snapshot: {report}')


def quality(job, attempt, report):
    if not report.exists():
        with tempfile.TemporaryDirectory(dir=report.parent) as temp:
            quality_source = APP / 'daily_quality_batch.py'
            result = subprocess.run([*SPARK, quality_source,
                '--input', job['silver'], '--delta-version', str(job['version']), '--day', job['day'],
                '--run-id', job['run'], '--attempt', str(attempt), '--output', temp,
                '--limits', APP / 'local-limits.json',
                '--audit', report.parent / 'quality_check_results'])
            produced = Path(temp) / 'verification.json'
            if produced.exists():
                produced.replace(report)
            result.check_returncode()
    require_pass(report, job, attempt)


def check_stage(path, job):
    body = path.read_bytes()
    expected_digest = path.with_suffix('.json.sha256').read_text()
    if json.loads((path.parent / 'inputs.json').read_text()) != job:
        raise ValueError('This list revision is already staged from a different source snapshot')
    if hashlib.sha256(body).hexdigest() != expected_digest:
        raise ValueError('Staged fallback checksum mismatch')
    data = json.loads(body)
    cutoff = utc(job['cutoff'])
    version = f"pop-{cutoff:%Y%m%dT%H%M%SZ}-r{job['revision']}"
    if (data['replay_run_id'] != job['run'] or utc(data['data_cutoff_at']) != cutoff
            or data['list_version'] != version):
        raise ValueError('Staged fallback belongs to another run, cutoff, or revision')


def rank(job, staged):
    if not staged.parent.exists():
        with tempfile.TemporaryDirectory(dir=staged.parent.parent) as temp:
            out = Path(temp) / staged.name
            subprocess.run([*SPARK, APP / 'fallback_popularity.py', '--october', job['october'],
                '--refined', job['silver'], '--delta-version', str(job['version']),
                '--replay-run-id', job['run'], '--revision', str(job['revision']),
                '--cutoff', job['cutoff'], '--processed-through', job['processed'], '--output', out],
                check=True)
            pin(out.parent / 'inputs.json', job)
            check_stage(out, job)
            # Publish the JSON and its checksum as a pair, once per revision.
            Path(temp).rename(staged.parent)
    check_stage(staged, job)


def main(phase):
    job, attempt = inputs()
    work = STATE / 'day-close' / job['run'] / job['day'] / f"r{job['revision']}"
    work.mkdir(parents=True, exist_ok=True)
    report = work / 'quality' / f'attempt-{attempt}' / 'verification.json'
    staged = work / 'staged' / 'popular.json'
    with (work / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        report.parent.mkdir(parents=True, exist_ok=True)
        pin(report.parent / 'inputs.json', job)
        if phase == 'quality':
            quality(job, attempt, report)
            return
        require_pass(report, job, attempt)
        if phase == 'rank':
            rank(job, staged)
            return
        check_stage(staged, job)
        bucket, endpoint = os.environ['FALLBACK_BUCKET'], os.environ['FALLBACK_ENDPOINT_URL']
        target = urlsplit(endpoint)
        if not bucket or target.scheme not in ('http', 'https') or not target.netloc:
            raise ValueError('Expected a fallback bucket and S3 endpoint')
        pin(work / 'destination.json', dict(bucket=bucket, endpoint=endpoint))
        subprocess.run([sys.executable, APP / 'publish_fallback_popularity.py',
                        '--staged', staged, '--bucket', bucket, '--endpoint-url', endpoint], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('quality', 'rank', 'publish'))
    main(parser.parse_args().phase)
