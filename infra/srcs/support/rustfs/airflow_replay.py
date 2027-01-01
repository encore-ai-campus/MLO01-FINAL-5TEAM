"""Per-replay additive grants and non-publishing probes for the on-prem Airflow worker."""
import base64
from datetime import datetime, timedelta, timezone
import json
import re
import subprocess
from uuid import uuid4
from xml.etree import ElementTree

BUCKET = 'team5-shop-test'
ENDPOINT = 'http://192.168.0.83:9000'
FIRST = datetime(2019, 11, 27, tzinfo=timezone.utc)
INTERVAL = 6
ARN = f'arn:aws:s3:::{BUCKET}/'


def schedule(run):
    return dict(REPLAY_RUN_ID=run, REPLAY_FIRST_CUTOFF_UTC=FIRST.strftime('%Y-%m-%dT%H:%M:%SZ'),
                REPLAY_INTERVAL_HOURS=str(INTERVAL))


def policy(run, end):
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', run) or not FIRST < end <= FIRST + timedelta(days=9):
        raise ValueError('Invalid November replay scope')
    candidates = []
    cutoff = FIRST
    while cutoff < end:
        for model in ('rec_model', 'conversion_model'):
            candidates.append(f'{ARN}trials/{run}-{cutoff:%Y%m%d%H}/{model}/*')
        cutoff += timedelta(hours=INTERVAL)
    return {'Version': '2012-10-17', 'Statement': [
        dict(Effect='Allow', Action=['s3:GetObject'], Resource=[f'{ARN}day-close/{run}/*']),
        dict(Effect='Allow', Action=['s3:GetObject', 's3:PutObject'], Resource=candidates),
    ]}


def _probe(auth, prefix, action):
    # No multipart upload is initiated. A fresh random upload ID cannot publish a model.
    write = action == 's3:PutObject'
    key = prefix + 'permission-check-' + uuid4().hex
    query = '?partNumber=1&uploadId=' + str(uuid4()) if write else ''
    cmd = ['curl', '-q', '--noproxy', '*', '--silent', '--max-time', '5', '--max-filesize', '16384',
           '--aws-sigv4', 'aws:amz:us-east-1:s3', '--config', '-', '--write-out', '\\n%{http_code}',
           '--request', 'PUT' if write else 'GET', f'{ENDPOINT}/{BUCKET}/{key}{query}']
    # Credentials only go to stdin. Never propagate an error response or subprocess input.
    try:
        result = subprocess.run(cmd, input=auth, capture_output=True, timeout=7, check=True)
        body, _, status = result.stdout.rpartition(b'\n')
        code = ElementTree.fromstring(body).findtext('Code')
    except (OSError, subprocess.SubprocessError, ElementTree.ParseError):
        raise RuntimeError(f'RustFS probe failed: {action} {prefix}') from None
    expected = 'NoSuchUpload' if write else 'NoSuchKey'
    if status != b'404' or code != expected:
        raise RuntimeError(f'RustFS permission not confirmed: {action} {prefix} HTTP {status[:3]!r}')


def verify(run, end, training, secret, *, registration=False):
    expected = dict(schedule(run), MODEL_BUCKET=BUCKET, AWS_ENDPOINT_URL_S3=ENDPOINT,
                    AWS_DEFAULT_REGION='us-east-1')
    if any(training.get(k) != v for k, v in expected.items()) or (
            training.get('TRAIN_RUN_TEMPLATE', '{run}-{hour}') != '{run}-{hour}'):
        raise ValueError('Airflow replay schedule, bucket or endpoint mismatch')
    try:
        user, password = (base64.b64decode(secret[k], validate=True).decode('ascii')
                          for k in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY'))
    except (ValueError, KeyError, TypeError):
        raise ValueError('Invalid airflow-model-access') from None
    if not user or ':' in user or not password or not (user + password).isprintable():
        raise ValueError('Invalid Airflow credentials')
    auth = ('user = ' + json.dumps(user + ':' + password) + '\n').encode()
    statements = policy(run, end)['Statement']
    for statement in (statements[1:] if registration else statements):
        for resource in statement['Resource']:
            for action in statement['Action']:
                _probe(auth, resource[len(ARN):-1], action)
