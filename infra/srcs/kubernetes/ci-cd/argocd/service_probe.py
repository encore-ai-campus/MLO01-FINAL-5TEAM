"""Run inside one selected container. Only emit redacted operational facts."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection, IncompleteRead
import json
import os
from pathlib import Path
import re
import signal
import sys
import time
import uuid


def require(condition, code):
    if not condition:
        raise ValueError(code)


# One delay budget per pod probe, shared across read-only HTTP calls.
READ_TIMEOUT = 30
RETRY_DELAYS = (5, 10, 20)


class TemporaryHTTPError(ValueError):
    """The local service may still be warming up."""


def _expired(signum, frame):
    raise TimeoutError('probe read deadline exceeded')


@contextmanager
def read_deadline():
    # This script runs as a standalone Linux process. Bound the whole response
    # even when individual socket reads keep returning small chunks.
    if not hasattr(signal, 'setitimer'):
        yield
        return
    previous = signal.signal(signal.SIGALRM, _expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, READ_TIMEOUT)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def read_with_retry(delays, *args):
    while True:
        try:
            with read_deadline():
                return request(*args, timeout=READ_TIMEOUT)
        except (TimeoutError, ConnectionError, IncompleteRead, TemporaryHTTPError):
            delay = next(delays, None)
            if delay is None:
                raise
            time.sleep(delay)


def request(port, path, payload=None, private=False, *, timeout=8):
    headers = {'Host': 'localhost:' + str(port), 'Content-Type': 'application/json'}
    if private:
        headers['Authorization'] = 'Bearer ' + Path('/run/secrets/recommendation_token').read_text().strip()
        headers['X-Request-ID'] = str(uuid.uuid4())
    conn = HTTPConnection('127.0.0.1', port, timeout=timeout)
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


def legacy_payment_schema(connection):
    # Pre-0010 pods do not contain TestPaymentOrder or its management command.
    # The current Django project uses a single default PostgreSQL connection.
    with connection.cursor() as cursor:
        cursor.execute("""SELECT NOT pg_is_in_recovery(),
            to_regclass('web.test_payment_order') IS NOT NULL,
            EXISTS (SELECT 1 FROM django_migrations WHERE app='store' AND name='0010_test_payment_order')""")
        require(cursor.fetchone() == (True, True, True), 'payment-writer-migration')
        cursor.execute("""SELECT has_table_privilege('web.test_payment_order','SELECT'),
            has_table_privilege('web.test_payment_order','INSERT'),
            has_table_privilege('web.test_payment_order','UPDATE')""")
        require(cursor.fetchone() == (True, True, True), 'payment-grants')
        cursor.execute("""SELECT checkout_id, cart_id, created_at, status, amount, rate, details, key_hash
                          FROM web.test_payment_order LIMIT 0""")


def payment_schema():
    import django
    from django.core.management import call_command, get_commands
    from django.db import connection
    from io import StringIO

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'cartsite.settings')
    django.setup()
    if 'check_payment_schema' in get_commands():
        call_command('check_payment_schema', stdout=StringIO())
        return 'verified'
    require(not Path('/app/store/migrations/0010_test_payment_order.py').exists(), 'missing-payment-check')
    legacy_payment_schema(connection)
    return 'legacy-verified'


def frontend():
    delays = iter(RETRY_DELAYS)
    page = read_with_retry(delays, 8080, '/store/')
    links = re.findall(r'href="(/store/products/[\w-]+/)(?:\?[^"]*)?"', page)
    require(links and 'product-card-link' in page, 'empty-catalog')
    require(read_with_retry(delays, 8080, '/static/storefront.css').strip(), 'missing-css')
    require('<html' in read_with_retry(delays, 8080, links[0]).lower(), 'missing-product')
    return {'catalog': True, 'detail': True, 'css': True, 'payment_schema': payment_schema()}


def recommendation_products(result):
    products = result.get('recommendations')
    require(isinstance(products, list) and 1 <= len(products) <= 3, 'missing-products')
    ids = []
    for product in products:
        require(re.fullmatch('[1-9][0-9]{0,18}', str(product)) and int(product) < 2**63, 'invalid-product')
        ids.append(int(product))
    require(len(ids) == len(set(ids)), 'duplicate-products')
    return ids


def check_recommendations(api, version):
    # A fresh browser has no action history. Only no_session permits a popularity response.
    context = dict(source='web', raw_session_id='web-' + str(uuid.uuid4()), limit=3,
                   replay_status='no_replay', replay_at=datetime.now(timezone.utc).isoformat())
    home = api('recommendations', dict(context, page='home', pending=False,
               last_action_position=dict(run_id=None, partition=0, offset=1)))
    require(home.get('status') == 'fallback' and home.get('is_fallback') is True
            and home.get('fallback_reason') == 'no_session'
            and re.fullmatch(r'pop-[0-9]{8}T[0-9]{6}Z-r[1-9][0-9]*', str(home.get('rec_model_version'))),
            'invalid-new-session-fallback')

    # Detail can serve model neighbors without a session event. Never accept a fallback as proof.
    for product in recommendation_products(home):
        detail = api('recommendations/detail', dict(context, page='detail', current_product_id=product))
        if (detail.get('status') == 'fallback' and detail.get('is_fallback') is True
                and detail.get('fallback_reason') == 'detail_no_neighbors'):
            continue
        require(detail.get('status') == 'ok' and detail.get('is_fallback') is False
                and detail.get('fallback_reason') is None and detail.get('ranking_mode') == 'item_neighbors'
                and detail.get('rec_model_version') == version, 'invalid-detail-model')
        require(product not in recommendation_products(detail), 'detail-returned-current-product')
        return
    raise ValueError('no-detail-neighbors')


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
    check_recommendations(api, facts['rec_model'][0])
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
        check = {'frontend': frontend, 'backend': backend, 'cart-worker': cart,
                 'conversion-request-worker': conversion, 'airflow': airflow, 'mlflow': mlflow}[sys.argv[1]]
        print(json.dumps(check()))
    except Exception as exc:
        sys.exit('probe failed: ' + type(exc).__name__)
