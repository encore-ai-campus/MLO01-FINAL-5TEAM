"""Publish all day-close artifacts through one replay-scoped manifest."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import boto3

from publish_fallback_popularity import json_bytes, put_immutable, read_object, verify_list
from run import inputs
from verify_tools import spark_session


def publish(job, report, fallback, interest_uri):
    bucket = os.environ['FALLBACK_BUCKET']
    s3 = boto3.client('s3', endpoint_url=os.environ['FALLBACK_ENDPOINT_URL'])
    root = f"day-close/{job['run']}"
    manifest_key = f'{root}/manifest.json'
    old, etag = read_object(s3, bucket, manifest_key)
    manifest = json.loads(old) if old is not None else {'run_id': job['run'], 'days': {}}
    if manifest['run_id'] != job['run']:
        raise ValueError('Publication manifest belongs to another replay')
    day = job['day']
    release = f'{root}/{day}/r{job["revision"]}'
    quality_body, fallback_body = report.read_bytes(), fallback.read_bytes()
    verify_list(fallback_body)
    entry = {'delta_version': job['version'], 'cutoff': job['cutoff'], 'revision': job['revision'],
             'interest': interest_uri}
    for label, body in (('quality', quality_body), ('fallback', fallback_body)):
        sha = hashlib.sha256(body).hexdigest()
        entry[label] = {'key': f'{release}/{label}-{sha}.json', 'sha256': sha}
    previous = manifest['days'].get(day)
    if previous:
        if any(previous[name] != entry[name] for name in ('delta_version', 'cutoff', 'revision', 'fallback')):
            raise ValueError('The day was already published with a different input')
        return
    if not interest_uri:
        raise ValueError('Interest results must be staged before publishing')
    for label, body in (('quality', quality_body), ('fallback', fallback_body)):
        put_immutable(s3, bucket, entry[label]['key'], body, 'application/json')
    manifest['days'][day] = entry
    precondition = {'IfMatch': etag} if old is not None else {'IfNoneMatch': '*'}
    s3.put_object(Bucket=bucket, Key=manifest_key, Body=json_bytes(manifest),
                  ContentType='application/json', **precondition)
    print(json.dumps({'published': manifest_key, 'day': day, 'delta_version': job['version']}), flush=True)


def interest(job, output, spark=None):
    from online_features.daily_interest import daily_interest, read_events
    from datetime import datetime

    if output.exists():
        return
    owns_session = spark is None
    if owns_session:
        spark = spark_session(output.parent)
    try:
        events = read_events(spark, job['silver'], job['version'], job['run'])
        uri = (f"s3a://{os.environ['FALLBACK_BUCKET']}/day-close/{job['run']}/{job['day']}/"
               f"r{job['revision']}/interest/{uuid4().hex}")
        daily_interest(events, datetime.fromisoformat(job['cutoff'])).write.mode('error').parquet(uri)
        from run import pin
        pin(output, {'uri': uri, 'delta_version': job['version']})
    finally:
        if owns_session:
            spark.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('interest', 'publish'))
    args = parser.parse_args()
    job, attempt = inputs()
    from run import STATE, check_stage, require_pass
    work = STATE / 'day-close' / job['run'] / job['day'] / f"r{job['revision']}"
    report = work / 'quality' / f'attempt-{attempt}' / 'verification.json'
    fallback = work / 'staged' / 'popular.json'
    marker = work / 'interest.json'
    require_pass(report, job, attempt)
    check_stage(fallback, job)
    if args.phase == 'interest':
        interest(job, marker)
    else:
        staged = json.loads(marker.read_text())
        if staged['delta_version'] != job['version']:
            raise ValueError('Interest snapshot version does not match the day-close inputs')
        if os.getenv('BOUNDARY_REDIS_URL'):
            from online_commit import publish_online
            spark = spark_session(work)
            try:
                changed = publish_online(job, report, fallback, staged['uri'], spark)
                print(json.dumps({'online_published': changed, 'run_id': job['run'],
                                  'day': job['day'], 'delta_version': job['version']}), flush=True)
            finally:
                spark.stop()
        else:
            publish(job, report, fallback, staged['uri'])


if __name__ == '__main__':
    main()
