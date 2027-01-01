"""Generate an operator-reviewed SSH guard overlay. Never install or run incoming code."""
import argparse
import ast
import hashlib
import inspect
import json
from pathlib import Path
import re

TEMPLATE = 'c1fcf83f4248c9c31b67b5a4cfd66e39ea83f9743b39561d90a923691288a031'
SOURCE = '8b25471352936b175349be232e9997236dd20c6d58ea7f076689e5fc2ed7170b'
PROBES = ('service_probe.py', 'activity_probe.py', 'stream_probe.py', 'retraining_guard.py')


def same_fields(actual, allowed):
    return len(actual) == len(allowed) and len(set(actual)) == len(actual) and set(actual) == set(allowed)


def exact_template(raw, allowed):
    """Accept permutations of the reviewed template only, never arbitrary Go expressions."""
    keys = re.findall(r'\(eq \$k "([A-Z0-9_]+)"\)', raw)
    if not keys or not any(same_fields(keys, group) for group in allowed):
        return False
    condition = ' '.join('(eq $k "' + key + '")' for key in keys)
    return raw == ('go-template={{range $k,$v := .data}}{{if or ' + condition
                   + '}}{{printf "%q:%q," $k $v}}{{end}}{{end}}')


def identity(name, obj, uid=None):
    meta = obj['metadata']
    if (not meta.get('uid') or meta.get('name') != name or meta.get('namespace') != 'default'
            or meta.get('deletionTimestamp') or (uid is not None and meta['uid'] != uid)):
        raise ValueError('unexpected resource identity')


def owned_pod(fetch, pod, dep, container):
    """Never derive a Deployment from the last segment of a Pod name."""
    if not re.fullmatch(re.escape(dep) + r'-[a-z0-9]{5,12}-[a-z0-9]{1,63}', pod):
        raise ValueError('invalid pod name')
    actual = fetch('pod', pod)
    identity(pod, actual)
    label = 'airflow-control' if dep == 'airflow' else dep
    if (actual['metadata']['labels']['app'] != label or actual['status']['phase'] != 'Running'
            or not any(c['name'] == container for c in actual['spec']['containers'])):
        raise ValueError('unexpected pod')
    for kind in ('ReplicaSet', 'Deployment'):
        ref, = [r for r in actual['metadata']['ownerReferences'] if r.get('controller') is True]
        name = ref['name']
        if ref['kind'] != kind or ref['apiVersion'] != 'apps/v1' or not ref.get('uid'):
            raise ValueError('invalid controller')
        if kind == 'ReplicaSet':
            if not re.fullmatch(re.escape(dep) + r'-[a-z0-9]{5,12}', name) or not pod.startswith(name + '-'):
                raise ValueError('unexpected replica set')
        elif name != dep:
            raise ValueError('unexpected deployment')
        actual = fetch(kind.lower(), name)
        identity(name, actual, ref['uid'])


def refresh_guard(original, hashes):
    # Regenerate only the digest table of a previously reviewed guard.
    marker = '        approved_hash = '
    prefix, mark, rest = original.partition(marker)
    if not mark or rest.count(marker):
        raise ValueError('unknown guard format')
    previous, sep, tail = rest.partition('.get(file)\n')
    if not sep:
        raise ValueError('invalid probe table')
    old = ast.literal_eval(previous)
    valid_hashes(old)
    normalized = prefix + mark + '{}' + sep + tail
    if hashlib.sha256(normalized.encode()).hexdigest() != TEMPLATE:
        raise ValueError('dispatcher changed outside probe table')
    return prefix + mark + repr(hashes) + sep + tail


def valid_hashes(hashes):
    if not isinstance(hashes, dict) or set(hashes) != set(PROBES) or not all(
            re.fullmatch('[a-f0-9]{64}', h) for h in hashes.values()):
        raise ValueError('invalid probe manifest')


def render_guard(original, hashes):
    valid_hashes(hashes)
    if '        approved_hash = ' in original:
        return refresh_guard(original, hashes)
    if hashlib.sha256(original.encode()).hexdigest() != SOURCE:
        raise ValueError('review the installed dispatcher before generating an upgrade')
    helper = '\n'.join(inspect.getsource(fn) for fn in (same_fields, exact_template, identity, owned_pod))
    start = original.index('def validate_pod(')
    end = original.index('def stream_data(', start)
    source = original[:start] + helper + '\n' + (
        'def validate_pod(pod,dep,container):\n    owned_pod(get,pod,dep,container)\n') + original[end:]
    source = source.replace("params in (C['envkeys'],material_query(C['envkeys']))",
                            "any(same_fields(params,k) for k in (C['envkeys'],material_query(C['envkeys'])))")
    source = source.replace("    for keys in C['runtime'].get(name,[]):", """    if (name in ('airflow-config','airflow-training') and q[:-1]==['get',kind,name,'-o']
            and exact_template(q[-1], C['runtime'][name])):
        return kube(*q)
    for keys in C['runtime'].get(name,[]):""")
    source = source.replace("    if a[:2]==['argocd','app']:", '''    if a[0]=='team5-probe-check':
        require(len(a)==4 and a[1] in C['check'] and C['check'][a[1]]==a[3])
        validate_exec(['exec','-i',a[2],'-c',a[3],'--','python','-B','-',a[1]],stdin.read(131073))
        return 'accepted'
    if a[:2]==['argocd','app']:''')
    return source.replace('    def trusted(file):', """    def trusted(file):
        from hashlib import sha256
        approved_hash = %r.get(file)
        if approved_hash and sha256(body.encode()).hexdigest()==approved_hash:
            verified=(BASE/(approved_hash+'-'+file)).read_text()
            require(verified==body)
            return verified""" % hashes)


def prepare(source, destination):
    files = {name: Path(__file__).with_name(name).read_text(encoding='utf8') for name in PROBES}
    hashes = {name: hashlib.sha256(body.encode()).hexdigest() for name, body in files.items()}
    valid_hashes(hashes)
    bundle = {hashes[name] + '-' + name: body for name, body in files.items()}
    if source is not None:
        guard = render_guard(source.read_text(encoding='utf8'), hashes)
        bundle['dispatch.py'] = guard
        hashes['dispatch.py'] = hashlib.sha256(guard.encode()).hexdigest()
    for name, body in bundle.items():
        compile(body, name, 'exec')
    destination.mkdir(mode=0o700)
    for name, body in bundle.items():
        with (destination / name).open('xb') as handle:
            handle.write(body.encode())
    (destination / 'manifest.json').write_text(json.dumps(hashes, indent=2), encoding='utf8')
    return hashes


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--review-only', action='store_true',
                        help='Stage LF-normalized probes and hashes only. No dispatcher or installation.')
    parser.add_argument('source', type=Path, nargs='?')
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    if args.review_only != (args.source is None):
        parser.error('Specify either --review-only or the previously reviewed SSH dispatcher')
    print(json.dumps(prepare(args.source, args.destination), sort_keys=True))
