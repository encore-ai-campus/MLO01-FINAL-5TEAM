"""Carry only reviewed non-secret inputs across agents. No access to Git or Kubernetes."""
from hashlib import sha256
import re

DAILY_SHA = 'bc66033fea6f21a86deec6d0968c8b60a710cf858706cec78ca4cc8a08250364'
DAILY = 'pod-template.yaml.txt'
NGINX = 'default.conf'


def daily(text):
    # Compare the exact reviewed template including its mounts, DAG and token policy.
    body = text.replace('\r\n', '\n')
    if body.count('__TASK_IMAGE__') != 1 or sha256(body.encode()).hexdigest() != DAILY_SHA:
        raise ValueError('Unreviewed GitOps daily task template')
    return body


def freeze(folder, files, revision):
    if not re.fullmatch('[a-f0-9]{40}', revision) or not files.keys() <= {NGINX, DAILY}:
        raise ValueError('Invalid GitOps input set')
    folder.mkdir(exist_ok=True)
    if folder.is_symlink():
        raise ValueError('Redirected GitOps input folder')
    hashes = {}
    for name, body in files.items():
        if not body.strip():
            raise ValueError('Empty GitOps input')
        with (folder / name).open('xb') as out:
            out.write(body)
        hashes[name] = sha256(body).hexdigest()
    return {'revision': revision, 'hashes': hashes}


def read(folder, frozen, name, revision):
    path = folder / name
    if (name not in (NGINX, DAILY) or frozen['revision'] != revision
            or path.resolve() != path.absolute() or not path.is_file()):
        raise ValueError('Missing, redirected or stale GitOps input')
    data = path.read_bytes()
    if sha256(data).hexdigest() != frozen['hashes'].get(name):
        raise ValueError('Changed GitOps input')
    return data
