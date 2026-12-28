"""Exercise one unmodified API worker against disposable loopback dependencies."""
from collections import Counter
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import sys
from threading import Condition, Thread
import time
from uuid import uuid4


AT = '2019-11-05T12:00:00.000Z'
POSITION = 'ci:0:1'
SESSION = 'web:00000000-0000-4000-8000-000000000001'
BROWSER = 'web-00000000-0000-4000-8000-000000000001'


def require(ok, detail):
    if not ok:
        raise AssertionError(detail)


def pointer(case, kind):
    key = 'rec/current.json' if kind == 'recommendation' else 'conversion/current.json'
    return json.loads(case[kind]['objects'][key])


def mismatched_selection(objects):
    # Keep the outer checksums valid so the loader must check selection vs. model.
    bad = objects.copy()
    key = 'rec/serving-selection.json'
    selection = json.loads(bad[key])
    selection['model_sha256'] = '0' * 64
    bad[key] = json.dumps(selection)
    manifest = json.loads(bad['rec/manifest.json'])
    manifest['checksums']['serving-selection.json'] = sha256(bad[key].encode()).hexdigest()
    bad['rec/manifest.json'] = json.dumps(manifest)
    current = json.loads(bad['rec/current.json'])
    current['bundle_sha256'] = sha256(bad['rec/manifest.json'].encode()).hexdigest()
    bad['rec/current.json'] = json.dumps(current)
    return bad


class ObjectReader(BaseHTTPRequestHandler):
    """Only the S3 GET transport is simulated. The application still uses boto3."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        with self.server.changed:
            body = self.server.objects.get(self.path)
            self.server.reads[self.path] += 1
            self.server.changed.notify_all()
        if body is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Bucket(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(('127.0.0.1', 9000), ObjectReader)
        self.changed = Condition()

    def publish(self, rec, conversion):
        with self.changed:
            self.objects = {'/ci-models/' + k: v.encode() for k, v in {**rec, **conversion}.items()}
            self.reads = Counter()

    def wait_for_rejected_candidate(self):
        # The second read proves the preceding refresh completed and was retried.
        with self.changed:
            require(self.changed.wait_for(
                lambda: self.reads['/ci-models/rec/serving-selection.json'] >= 2, timeout=15),
                'API did not retry the invalid ranking selection')


def seed_session():
    from redis import Redis

    with Redis(host='127.0.0.1', db=1, decode_responses=True, socket_timeout=3) as client:
        client.hset('rec:redis:recovered', mapping={
            'redis_run_id': client.info('server')['run_id'], 'checked_at': AT, 'replay_run_id': ''})
        client.hset('rec:feat:current_session:' + BROWSER, mapping={
            'session_id': SESSION, 'processed_position': POSITION, 'last_accepted_at': AT})
        key = 'rec:feat:session:' + SESSION
        client.hset(key, mapping={
            'feature_revision': POSITION, 'as_of': AT, 'available_at': AT,
            'features': json.dumps({'session_start_event_id': SESSION, 'last_event_id': SESSION, 'event_count': 1})})
        client.rpush(key + ':events', json.dumps({
            'event_id': SESSION, 'session_id': SESSION, 'session_start_event_id': SESSION,
            'raw_session_id': BROWSER, 'source': 'web', 'event_type': 'view',
            'event_seq': 1, 'product_id': '1', 'occurred_at': AT, 'user_id': None}))


def request(path, payload=None):
    request_id = str(uuid4())
    token = Path('/run/secrets/recommendation_token').read_text().strip()
    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json', 'X-Request-ID': request_id}
    conn = HTTPConnection('127.0.0.1', 8000, timeout=8)
    try:
        conn.request('GET' if payload is None else 'POST', '/internal/' + path,
                     body=None if payload is None else json.dumps(payload), headers=headers)
        response = conn.getresponse()
        result = json.loads(response.read())
        if payload is not None:
            require(response.status == 200, (path, response.status, result))
            if path == 'recommendations':
                require(response.getheader('X-Request-ID') == result['request_id'] == request_id, 'Request ID')
        return response.status, result
    finally:
        conn.close()


def await_models(case):
    for name, kind in [('rec_model', 'recommendation'), ('conversion_model', 'conversion')]:
        ref = pointer(case, kind)
        version = name + '_version'
        deadline = time.monotonic() + 30
        while True:
            try:
                status, last = request('model-version/' + name)
                if status == 200 and last[version] == ref[version] and last['bundle_sha256'] == ref['bundle_sha256']:
                    break
                require(status in (200, 503), (name, status, last))
            except ConnectionRefusedError:
                last = 'API starting'
            require(time.monotonic() < deadline, (name, 'model did not load', last))
            time.sleep(.15)


def check_recommendations(case, expected_ids):
    ref = pointer(case, 'recommendation')
    _, result = request('recommendations', {
        'source': 'web', 'page': 'home', 'pending': False, 'raw_session_id': BROWSER, 'limit': 3,
        'replay_status': 'no_replay', 'replay_at': AT,
        'last_action_position': {'run_id': None, 'partition': 0, 'offset': 1}})
    require(result['status'] == 'ok' and result['is_fallback'] is False, result)
    require(result['rec_model_version'] == ref['rec_model_version']
            and result['ranker_version'] == ref['settings']['ranker_version']
            and result['retriever_version'] == ref['settings']['retriever_version']
            and result['ranking_mode'] == 'protected_interest_then_lightgbm'
            and result['feature_revision'] == POSITION, result)
    ids = result['recommendations']
    require(ids == expected_ids, ('Unexpected product order', expected_ids, ids))
    require([(item['item_id'], item['rank']) for item in result['items']] ==
            [(pid, rank) for rank, pid in enumerate(ids, 1)], result)
    print('POST recommendations 200', result['rec_model_version'], 'is_fallback=false', ids, flush=True)


def check_predictions(case):
    import psycopg

    ref = pointer(case, 'conversion')
    version = ref['conversion_model_version']
    data = case['conversion']
    require(len(data['rows']) == 4, 'Expected four purchase events per version')
    with psycopg.connect('postgresql://postgres:ci-only@127.0.0.1:5432/model_ci') as conn:
        for number, (inputs, expected) in enumerate(zip(data['rows'], data['expected'], strict=True)):
            event = f'{version}-{number}'
            body = {'schema_version': '2', 'source': 'test', 'replay_run_id': None, 'user_id': None,
                    'raw_session_id': None, 'session_id': SESSION, 'sequence': number + 1,
                    'event_type': 'view', 'event_id': event, 'input_event_id': event,
                    'occurred_at': AT, 'input_occurred_at': AT, 'produced_at': AT, 'replay_clock_at': AT,
                    'input_version': ref['settings']['input_version'], 'feature_revision': POSITION,
                    'inputs': inputs}
            _, result = request('conversion-predictions', body)
            require(result['status'] == 'ok' and result['reason'] is None
                    and result['conversion_model_version'] == version
                    and result['model_bundle_sha256'] == ref['bundle_sha256']
                    and result['coupon_eligible'] is expected['coupon_eligible']
                    and math.isclose(result['purchase_probability'], expected['purchase_probability'],
                                     rel_tol=1e-7, abs_tol=1e-9), result)
            rows = conn.execute(
                "SELECT prediction_id, conversion_model_version, model_bundle_sha256, purchase_probability "
                "FROM conversion.prediction WHERE source='test' AND event_id=%s", (event,)).fetchall()
            require(rows == [(result['prediction_id'], version, ref['bundle_sha256'],
                              result['purchase_probability'])], rows)
    print('POST conversion-predictions 200', version, '4 calibrated predictions verified in PostgreSQL', flush=True)


def main():
    case = json.load(sys.stdin)
    updated = case['next']
    first, second = case['recommendation']['objects'], updated['recommendation']['objects']
    purchase = case['conversion']['objects']
    for kind, field in [('recommendation', 'rec_model_version'), ('conversion', 'conversion_model_version')]:
        before, after = pointer(case, kind), pointer(updated, kind)
        require(before[field] != after[field] and before['bundle_sha256'] != after['bundle_sha256'],
                f'{kind} version and bundle must both change')
    require(first['rec/ranker.txt'] != second['rec/ranker.txt'], 'Recommendation model must change')
    require(purchase['conversion/purchase.json'] != updated['conversion']['objects']['conversion/purchase.json'],
            'Conversion bundle must change')
    seed_session()
    with Bucket() as bucket:
        bucket.publish(first, purchase)
        Thread(target=bucket.serve_forever, daemon=True).start()
        first_ids = ['2', '3', '4']
        try:
            await_models(case)
            check_recommendations(case, first_ids)
            check_predictions(case)
            bucket.publish(mismatched_selection(second), purchase)
            bucket.wait_for_rejected_candidate()
            await_models(case)
            check_recommendations(case, first_ids)
            print('Rejected mismatched selection and retained the last valid model', flush=True)
            bucket.publish(second, updated['conversion']['objects'])
            await_models(updated)
            check_recommendations(updated, ['3', '4', '5'])
            check_predictions(updated)
        finally:
            bucket.shutdown()


if __name__ == '__main__':
    main()
