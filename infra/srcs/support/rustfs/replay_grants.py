"""Add exact per-run grants to pinned Airflow identities. No replacement or detach operations."""
import base64
from hashlib import sha256
import json
import subprocess
from urllib.parse import quote

from infra.srcs.support.rustfs import airflow_replay as ar

TARGETS = {'airflow-model-access': 'AIRFLOW_ACCESS_KEY_ID', 'mlflow-env': 'MLFLOW_ACCESS_KEY_ID'}
ADMIN = ar.ENDPOINT + '/rustfs/admin/v3/'
ATTACH = 'idp/builtin/policy/attach'


class MissingGrants(RuntimeError):
    def __init__(self, pending):
        self.pending = pending
        role = next(iter(pending))
        resource, action = min(pending[role][1])
        super().__init__(f'{role}: missing {action} {resource}')


def delta(run, end, role, denied):
    """Reconstruct the allowlist, never use a file or object-store response as grant input."""
    statements = ar.policy(run, end)['Statement']
    if role == 'mlflow-env':
        statements = statements[1:]
    allowed = {(r, a) for row in statements for r in row['Resource'] for a in row['Action']}
    if role not in TARGETS or not denied or not denied <= allowed:
        raise ValueError('Invalid replay permission scope')
    groups = {}
    for resource in sorted({r for r, _ in denied}):
        actions = tuple(sorted(a for r, a in denied if r == resource))
        groups.setdefault(actions, []).append(resource)
    rules = [dict(Effect='Allow', Action=list(actions), Resource=resources)
             for actions, resources in sorted(groups.items())]
    return dict(Version='2012-10-17', Statement=rules)


def _request(auth, path, method='GET', body=None):
    # Even the user-info URL and attach body contain identifiers. Keep these off argv.
    config = auth + ('url = ' + json.dumps(ADMIN + path) + '\n').encode()
    if body is not None:
        payload = json.dumps(body, separators=(',', ':'))
        config += ('data-binary = ' + json.dumps(payload) + '\n').encode()
    cmd = ['curl', '-q', '--noproxy', '*', '--silent', '--max-time', '10', '--max-filesize', '4194304',
           '--aws-sigv4', 'aws:amz:us-east-1:s3', '--config', '-', '--write-out', '\\n%{http_code}',
           '--header', 'Content-Type: application/json', '--request', method]
    try:
        result = subprocess.run(cmd, input=config, capture_output=True, check=True, timeout=12)
        raw, _, status = result.stdout.rpartition(b'\n')
        if status not in (b'200', b'204'):
            raise RuntimeError('RustFS admin request rejected')
        if method == 'GET':
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError
            return data
    except (ValueError, subprocess.SubprocessError, OSError):
        raise RuntimeError('RustFS admin response unavailable or invalid') from None


def _bindings(auth, user):
    info = _request(auth, 'user-info?accessKey=' + quote(user, safe=''))
    if info.get('status') not in ('enabled', 'on') or not isinstance(info.get('policyName'), str):
        raise RuntimeError('Cannot verify enabled RustFS user or policy bindings')
    return {n.strip() for n in info['policyName'].split(',') if n.strip()}


def _canonical(value):
    # RustFS may reorder the arrays in a returned IAM policy.
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return sorted(map(_canonical, value), key=lambda x: json.dumps(x, sort_keys=True))
    return value


def _check_policy(policies, name, desired):
    if name not in policies or _canonical(policies[name]) != _canonical(desired):
        raise RuntimeError('Unexpected RustFS policy content, refusing to overwrite or attach')


def _plan(auth, user, role, desired):
    fingerprint = sha256(json.dumps(desired, sort_keys=True).encode()).hexdigest()[:32]
    name = f'replay-{role}-{fingerprint}'
    existing = _bindings(auth, user)
    policies = _request(auth, 'list-canned-policies')
    if name in existing:
        raise RuntimeError(f'{role}: grant already attached but access still denied')
    if name in policies:
        _check_policy(policies, name, desired)
    return user, existing, name, desired


def _attach(auth, plan):
    user, existing, name, desired = plan
    if _bindings(auth, user) != existing:
        raise RuntimeError('RustFS bindings changed before policy creation')
    if name not in _request(auth, 'list-canned-policies'):
        _request(auth, 'add-canned-policy?name=' + name, 'PUT', desired)
    _check_policy(_request(auth, 'list-canned-policies'), name, desired)
    if _bindings(auth, user) != existing:
        raise RuntimeError('RustFS bindings changed before attach')
    # The set-user-or-group-policy endpoint can discard existing grants. Never fall back to it.
    _request(auth, ATTACH, 'POST', dict(user=user, policies=[name]))
    if _bindings(auth, user) != existing | {name}:
        raise RuntimeError('RustFS policy attachment not confirmed')
    _check_policy(_request(auth, 'list-canned-policies'), name, desired)


def apply_missing(run, end, pending, manager):
    admin, auth = ar.credentials(manager)
    try:
        pins = {role: base64.b64decode(manager[key], validate=True).decode('ascii')
                for role, key in TARGETS.items()}
    except (ValueError, TypeError, KeyError):
        raise RuntimeError('Missing RustFS grant target identifiers') from None
    if len({admin, *pins.values()}) != 3 or not all(pins.values()):
        raise RuntimeError('Expected separate manager and worker identities')
    plans = []
    for role, (user, denied) in pending.items():
        if role not in pins or user != pins[role]:
            raise RuntimeError('Unexpected RustFS grant target')
        plans.append(_plan(auth, user, role, delta(run, end, role, denied)))
    for plan in plans:
        _attach(auth, plan)
