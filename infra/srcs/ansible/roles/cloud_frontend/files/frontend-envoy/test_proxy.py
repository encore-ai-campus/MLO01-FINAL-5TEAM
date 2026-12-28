"""Isolated Docker smoke test. No published ports, cluster or AWS credentials."""
import os
from pathlib import Path
import subprocess
import time
import uuid

import yaml

ROOT = Path(__file__).resolve().parent
MOCK = """
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json, sys
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        payload = json.dumps([sys.argv[1], self.headers.get('Host'),
                              self.headers.get('CloudFront-Forwarded-Proto')]).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
ThreadingHTTPServer(('0.0.0.0', 8080), Handler).serve_forever()
"""
CHECK = """
import http.client, json, sys, time
def request(path):
    conn = http.client.HTTPConnection(sys.argv[1], 8080, timeout=3)
    conn.request('GET', path, headers={'Host':'shop.example.test',
                                      'CloudFront-Forwarded-Proto':'https'})
    resp = conn.getresponse()
    assert resp.status == 200, resp.status
    pod, host, proto = json.loads(resp.read())
    assert (host, proto) == ('shop.example.test','https'), (host, proto)
    conn.close()
    return pod
expected = set(sys.argv[2:])
for _ in range(20):
    try:
        seen = {request('/static/storefront.css') for _ in range(12)}
        seen.add(request('/api/recommendations/'))
        if seen == expected:
            print('HTTP 200, Host and protocol preserved:', sorted(seen))
            break
    except (OSError, http.client.HTTPException, AssertionError) as exc:
        print(exc)
    time.sleep(0.5)
else:
    raise SystemExit('Unexpected upstream response')
"""


def docker(*args, source=None):
    return subprocess.run(
        ['docker', *args], input=source, text=True, check=True,
        stdout=subprocess.PIPE, timeout=45,
    ).stdout.strip()


def main():
    prefix = 'envoy432-' + uuid.uuid4().hex[:10]
    containers = []
    image = os.environ.get('ENVOY_TEST_IMAGE', 'envoyproxy/envoy:v1.40.2')

    def start(*args):
        cid = docker('run', '--pull=never', '-d', '--network', prefix, *args)
        containers.append(cid)
        return cid

    def probe(proxy, *servers):
        print(docker('exec', '-i', client, 'python', '-', proxy, *servers, source=CHECK))

    # Use the actual readiness command, including the upstream HTTP check.
    rendered = subprocess.check_output(
        ['kubectl', 'kustomize', str(ROOT)], text=True, encoding='utf-8')
    deployment = next(doc for doc in yaml.safe_load_all(rendered) if doc['kind'] == 'Deployment')
    container = deployment['spec']['template']['spec']['containers'][0]
    readiness = container['readinessProbe']['exec']['command'][-1]
    network = docker('network', 'create', '--internal', prefix)
    try:
        servers = [start('--network-alias', 'frontend-headless', 'python:3.12-slim',
                         'python', '-c', MOCK, name) for name in ('a', 'b')]
        client = start('python:3.12-slim', 'sleep', '180')
        proxies = []
        for name in ('edge-a', 'edge-b'):
            proxies.append(start('--network-alias', name, '--user', '101',
                                 '--cap-drop', 'ALL', '--entrypoint', 'envoy',
                                 '--mount', f'type=bind,source={ROOT},target=/cfg,readonly',
                                 image, '-c', '/cfg/envoy.yaml', '--concurrency', '1'))
            probe(name, 'a', 'b')
            docker('exec', proxies[-1], '/bin/bash', '-ec', readiness)
        docker('stop', '-t', '1', servers[0])
        time.sleep(4)
        probe('edge-a', 'b')
        docker('stop', '-t', '1', proxies[0])
        probe('edge-b', 'b')
        docker('stop', '-t', '1', servers[1])
        time.sleep(4)
        docker('exec', proxies[1], '/bin/bash', '-ec',
               'if ( ' + readiness + ' ); then exit 1; fi')
        print('No healthy frontend: readiness correctly failed')
        docker('start', servers[0], servers[1])
        probe('edge-b', 'a', 'b')
        docker('exec', proxies[1], '/bin/bash', '-ec', readiness)
    finally:
        for cid in reversed(containers):
            docker('rm', '-f', cid)
        docker('network', 'rm', network)


if __name__ == '__main__':
    main()
