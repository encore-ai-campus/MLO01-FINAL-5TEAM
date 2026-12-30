"""Operate only on the idle, isolated Jenkins Docker store, never on a node socket."""
import base64
import http.client
import json
import os
from pathlib import Path
import re
import socket
import time
from urllib.parse import quote, urlencode

REPO = 'seonghyeonjo2/final-project'
MOUNT = Path('/var/lib/docker')
DIGEST = re.compile(r'sha256:[a-f0-9]{64}')
TAG = re.compile(r'(web|api|conversion-worker|data06|spark-stream|spark-decision|daily-batch|'
                 r'airflow-control|airflow-task|mlflow|ml-train)-sha-([0-9a-f]{7}|[0-9a-f]{40})')
DAY = 86400


class Engine(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(90)
        self.sock.connect('/run/engine/docker.sock')


def docker(path, method='GET'):
    conn = Engine('localhost')
    try:
        conn.request(method, '/v1.52' + path)
        reply = conn.getresponse()
        if reply.status != 200:
            raise RuntimeError(f'Local Docker {method} HTTP {reply.status}')
        return json.load(reply)
    finally:
        conn.close()


def token():
    secret = Path('/registry')
    credentials = ':'.join((secret / key).read_text().strip() for key in ('username', 'token'))
    basic = base64.b64encode(credentials.encode()).decode()
    conn = http.client.HTTPSConnection('auth.docker.io', timeout=15)
    try:
        conn.request('GET', '/token?service=registry.docker.io&scope=repository:' + REPO + ':pull',
                     headers={'Authorization': 'Basic ' + basic})
        reply = conn.getresponse()
        if reply.status != 200:
            raise RuntimeError(f'Docker Hub auth HTTP {reply.status}')
        return json.load(reply)['token']
    finally:
        conn.close()


def remote(tag, bearer):
    accept = ', '.join('application/' + kind for kind in (
        'vnd.oci.image.index.v1+json', 'vnd.oci.image.manifest.v1+json',
        'vnd.docker.distribution.manifest.list.v2+json', 'vnd.docker.distribution.manifest.v2+json'))
    conn = http.client.HTTPSConnection('registry-1.docker.io', timeout=12)
    try:
        conn.request('HEAD', f'/v2/{REPO}/manifests/{tag}',
                     headers={'Authorization': 'Bearer ' + bearer, 'Accept': accept})
        reply = conn.getresponse()
        if reply.status == 404:
            return None
        if reply.status != 200:
            raise RuntimeError(f'Docker Hub manifest HTTP {reply.status}')
        return reply.getheader('Docker-Content-Digest')
    finally:
        conn.close()


def candidates(images, pins, now):
    groups = {}
    for image in images:
        for ref in image.get('RepoTags') or []:
            repo, _, tag = ref.partition(':')
            match = TAG.fullmatch(tag)
            if repo == REPO and match:
                groups.setdefault(match[1], []).append((image['Created'], tag, image))
    for group in groups.values():
        # Keep ties at the retention boundary as well.
        if len(group) < 3:
            continue
        boundary = sorted((row[0] for row in group), reverse=True)[1]
        for created, tag, image in group:
            if not 0 < created < min(boundary, now - DAY):
                continue
            digest = unpinned_digest(image, pins)
            if digest:
                yield tag, image['Id'], digest


def unpinned_digest(image, pins):
    digests = {s.split('@')[-1] for s in image.get('RepoDigests') or []
               if s.startswith((REPO + '@', 'docker.io/' + REPO + '@'))}
    if len(digests) != 1 or pins.intersection(digests):
        return None
    digest, = digests
    if DIGEST.fullmatch(digest) and DIGEST.fullmatch(image['Id']):
        return digest
    return None


def aliases(tag, ident, digest, info):
    role, sha = TAG.fullmatch(tag).groups()
    labels = info['Config'].get('Labels') or {}
    revision = labels.get('org.opencontainers.image.revision', '')
    if not re.fullmatch('[0-9a-f]{40}', revision) or sha != (revision if role == 'ml-train' else revision[:7]):
        return []
    refs = set(info.get('RepoTags') or [])
    digests = set(info.get('RepoDigests') or [])
    main = REPO + ':' + tag
    if info['Id'] != ident or main not in refs or not {REPO+'@'+digest, 'docker.io/'+REPO+'@'+digest} & digests:
        return []
    prefix = {'api': r'team5-api-ci-\d+-\d+', 'web': r'storefront-ci-\d+-\d+'}.get(role, 'team5-ci-local')
    others = sorted(refs - {main})
    if any(not re.fullmatch(prefix + ':' + tag, name) for name in others):
        return []
    return others + [main]


def used():
    containers = docker('/containers/json?all=1')
    if any(c['State'] not in ('created', 'exited', 'dead') for c in containers):
        raise RuntimeError('Non-idle daemon')
    return {c['ImageID'] for c in containers}


def remove(item, bearer):
    tag, ident, digest = item
    if ident in used() or remote(tag, bearer) != digest:
        return False
    refs = aliases(tag, ident, digest, docker('/images/' + ident + '/json'))
    for name in refs:
        path = '/images/' + quote(name, safe='/:')
        if docker(path + '/json')['Id'] != ident or ident in used():
            raise RuntimeError('Local image changed during cleanup')
        docker(path + '?force=false&noprune=true', 'DELETE')
    if refs:
        print('removed', tag, 'references', len(refs), flush=True)
    return bool(refs)


def free():
    stats = os.statvfs(MOUNT)
    if stats.f_blocks * stats.f_frsize < 50 * 1024**3:
        raise RuntimeError('Unexpected build disk size')
    return stats.f_bavail * stats.f_frsize


def cleanup(pins):
    if not pins or not all(DIGEST.fullmatch(v) for v in pins):
        raise ValueError('Missing protected image list')
    if docker('/info')['DockerRootDir'] != str(MOUNT) or not (MOUNT / '.team5-jenkins-build').is_file():
        raise RuntimeError('Not the Jenkins build store')
    used()
    before = free()
    removed = 0
    try:
        items = list(candidates(docker('/images/json'), pins, time.time()))
        bearer = token() if items else None
        for item in items:
            if remove(item, bearer):
                removed += 1
        used()
        query = urlencode({'all': 'false', 'filters': json.dumps({'until': ['24h']})})
        result = docker('/build/prune?' + query, 'POST')
        print('cache_bytes', result['SpaceReclaimed'])
    finally:
        after = free()
        print('removed_images', removed, 'before_bytes', before, 'after_bytes', after,
              'free_delta_bytes', after - before)


if __name__ == '__main__':
    cleanup(set(os.environ['PROTECTED_DIGESTS'].split(',')))
