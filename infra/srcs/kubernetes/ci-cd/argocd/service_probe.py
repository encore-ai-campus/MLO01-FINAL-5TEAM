"""Run inside one selected container. Only emit redacted operational facts."""
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection, IncompleteRead
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid


def require(condition, code):
    if not condition:
        raise ValueError(code)


# One delay budget per pod probe, shared across read-only HTTP calls.
RETRY_DELAYS = (5, 10, 20)


class TemporaryHTTPError(ValueError):
    """The local service may still be warming up."""


def read_with_retry(delays, *args):
    while True:
        try:
            return request(*args)
        except (TimeoutError, ConnectionError, IncompleteRead, TemporaryHTTPError):
            delay = next(delays, None)
            if delay is None:
                raise
            time.sleep(delay)


def request(port, path, payload=None, private=False):
    headers = {'Host': 'localhost:' + str(port), 'Content-Type': 'application/json'}
    if private:
        headers['Authorization'] = 'Bearer ' + Path('/run/secrets/recommendation_token').read_text().strip()
        headers['X-Request-ID'] = str(uuid.uuid4())
    conn = HTTPConnection('127.0.0.1', port, timeout=8)
    try:
        conn.request('GET' if payload is None else 'POST', path,
                     None if payload is None else json.dumps(payload), headers)
        response = conn.getresponse()
        if response.status in (408, 429, 500, 502, 503, 504):
            raise TemporaryHTTPError('http-' + str(response.status))
        require(response.status == 200, 'http-' + str(response.status))
        # HTTPResponse.read(limit) can return a short body without raising IncompleteRead.
        expected = response.length
        body = response.read(4_000_000)
        if expected is not None and len(body) < min(expected, 4_000_000):
            raise IncompleteRead(b'')
        return body.decode()
    finally:
        conn.close()


def backend():
    delays = iter(RETRY_DELAYS)

    def api(path, data=None):
        return json.loads(read_with_retry(delays, 8000, '/internal/' + path, data, True))
    facts = {}
    for model in ('rec_model', 'conversion_model'):
        data = api('model-version/' + model)
        version = data[model + '_version']
        require(version and re.fullmatch('[a-f0-9]{64}', data['bundle_sha256']), 'invalid-model')
        facts[model] = [version, data['bundle_sha256']]
    # The prediction endpoint persists requests. A dedicated test fixture is opt-in.
    fixture = Path('/run/cd-check/conversion.json')
    facts['prediction'] = 'ci-only'
    if fixture.is_file():
        body = json.loads(fixture.read_bytes())
        require(body['source'] == 'test' and not any(body.get(k) for k in
                ('user_id', 'raw_session_id', 'replay_run_id')), 'unsafe-fixture')
        body['event_id'] = body['input_event_id'] = 'cd-' + str(uuid.uuid4())
        answer = json.loads(request(8000, '/internal/conversion-predictions', body, True))
        require(answer['status'] == 'ok' and 0 <= answer['purchase_probability'] <= 1
                and [answer['conversion_model_version'], answer['model_bundle_sha256']] ==
                facts['conversion_model'], 'invalid-prediction')
        facts['prediction'] = 'verified'
    return facts


def cart():
    require(Path('/tmp/team5-worker-drain/ready').is_file(), 'worker-drain-protocol')
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'cartsite.settings')
    import django
    django.setup()
    from store.projection import CartAction, redis_client
    require(redis_client().ping(), 'redis-unavailable')
    overdue = CartAction.objects.filter(delivery_status='pending',
                                        eligible_at__lt=datetime.now(timezone.utc) - timedelta(minutes=5)).exists()
    require(not overdue, 'cart-backlog')
    return {'redis': True, 'db': True, 'overdue': False}


def conversion():
    require(Path('/tmp/team5-worker-drain/ready').is_file(), 'worker-drain-protocol')
    text = request(9108, '/metrics')
    lag = re.findall(r'^rec_conversion_request_lag_available\{[^}]+\}\s+([\d.]+)', text, re.M)
    require(lag and all(float(x) == 1 for x in lag), 'kafka-unavailable')
    for key in ('commit_errors_total', 'configuration_errors_total', 'failed_publish_errors_total'):
        require(float(re.search('^rec_conversion_request_' + key + r'\s+([\d.]+)', text, re.M)[1]) == 0,
                'worker-errors')
    return {'partitions': len(lag)}


def airflow():
    import yaml
    require(json.loads(request(8080, '/api/v2/version')).get('version'), 'airflow-api')
    require(request(8974, '/health'), 'scheduler')
    pod = yaml.safe_load(Path('/opt/airflow/executor/pod_template_file.yaml').read_bytes())
    c = pod['spec']['containers'][0]
    commit, = [v['value'] for v in c['env'] if v['name'] == 'ML_TRAINING_GIT_COMMIT']
    require(':ml-train-sha-' + commit + '@sha256:' in c['image'], 'training-version')
    return {'worker': c['image'], 'commit': commit}


def mlflow():
    require(request(5000, '/health'), 'mlflow-health')
    result = json.loads(request(5000, '/api/2.0/mlflow/experiments/search', {'max_results': 1}))
    rows = result.get('experiments') if isinstance(result, dict) else None
    require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
            and isinstance(rows[0].get('experiment_id'), str) and rows[0]['experiment_id'].strip(),
            'mlflow-store')
    return {'store': True}


if __name__ == '__main__':
    try:
        check = {'backend': backend, 'cart-worker': cart,
                 'conversion-request-worker': conversion, 'airflow': airflow, 'mlflow': mlflow}[sys.argv[1]]
        print(json.dumps(check()))
    except Exception as exc:
        sys.exit('probe failed: ' + type(exc).__name__)
