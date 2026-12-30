"""Produce a review-only, LF-normalized bundle. No remote operations or installation."""
import argparse
import hashlib
from pathlib import Path

REVIEWED = '6269a430adc1875ab97afc7154c3656ccaacb176afc4422686ef7363f6120d6b'
MARK = '    dep,expected=STREAMS[app]\n'
FILES = """    if params[1:]==['files']:
        roles={'redis-consumer':'redis-consumer','redis-recovery-watcher':'watcher'}
        require(py=='python3' and app in roles and c==roles[app] and target.startswith('pod/'))
        approved=trusted('stream_probe.py')
        validate_pod(target[4:],app,c)
        return approved
"""
LIVE = """    if app=='live-decision':
        require(py=='python3' and params==['live-decision'] and c==app and target.startswith('pod/'))
        approved=trusted('live_probe.py')
        validate_pod(target[4:],app,c)
        return approved
"""
PROBES = ('activity_probe.py', 'stream_probe.py', 'service_probe.py', 'live_probe.py')


DEV = {
    'activity_probe.py': 'b90feb81fa4b4d87e3dc5ac0eeec28360252ac23881944c973788e78b3e15825',
    'stream_probe.py': 'a8282414b006e2cb2fd3e08a35d36a5ff4f408ca1bd19dc6b0a626257a075619',
}
TRUST = '        require(script==body)\n'
BRIDGE = """        reviewed=%r
        if file in reviewed and script!=body:
            from hashlib import sha256
            script=(BASE/('dev-82cd646a-'+file)).read_text()
            require(sha256(script.encode()).hexdigest()==reviewed[file])
""" % DEV


INSTALLED = '7fbec647ff9b65541c62c598166e4a880b7ec0197d40f97134776cde3db8ef0a'
OLD_ROOT = "    root=get('configmap','delta-storage')['data']['DATA06_CHECKPOINT_ROOT'].rstrip('/')"
FEEDBACK_ROOT = 's3a://team5-shop-test/checkpoints/data08-crossvm/feedback-6ac79500'
ROOT_CHECK = f'''    if app=='feedback-bronze-1216':
        containers=get('deployment',dep)['spec']['template']['spec']['containers']
        container,=[item for item in containers if item['name']==c]
        field,=[item for item in container.get('env',[]) if item['name']=='DATA06_CHECKPOINT_ROOT']
        require('valueFrom' not in field and field['value'].rstrip('/')=={FEEDBACK_ROOT!r})
        root={FEEDBACK_ROOT!r}
    else:
    {OLD_ROOT}'''


def checkpoint_guard(source):
    if source.count(OLD_ROOT) != 1:
        raise ValueError('unexpected checkpoint root check')
    return source.replace(OLD_ROOT, ROOT_CHECK)


def render(original, *, bridge=False):
    if hashlib.sha256(original.encode()).hexdigest() == INSTALLED:
        if not bridge:
            raise ValueError('preserve the installed dev bridge')
        if original.count(MARK) != 1:
            raise ValueError('unexpected stream dispatcher')
        return checkpoint_guard(original.replace(MARK, LIVE + MARK))
    if hashlib.sha256(original.encode()).hexdigest() != REVIEWED or original.count(MARK) != 1:
        raise ValueError('unreviewed SSH dispatcher')
    if bridge:
        if original.count(TRUST) != 1:
            raise ValueError('unexpected trusted probe check')
        original = original.replace(TRUST, BRIDGE + TRUST)
    return checkpoint_guard(original.replace(MARK, FILES + LIVE + MARK))


def reviewed_dev(directory):
    result = {}
    for name, expected in DEV.items():
        data = (directory / name).read_text(encoding='utf8')
        if hashlib.sha256(data.encode()).hexdigest() != expected:
            raise ValueError('unreviewed dev probe: ' + name)
        result['dev-82cd646a-' + name] = data
    return result


def prepare(source, destination, *, dev=None):
    content = {'dispatch.py': render(source.read_text(encoding='utf8'), bridge=dev is not None)}
    if dev is not None:
        content.update(reviewed_dev(dev))
    for name in PROBES:
        content[name] = Path(__file__).with_name(name).read_text(encoding='utf8')
    for name, script in content.items():
        compile(script, name, 'exec')
    destination.mkdir(mode=0o700)
    for name, script in content.items():
        with (destination / name).open('xb') as output:
            output.write(script.encode())
        print(hashlib.sha256(script.encode()).hexdigest(), name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--dev', type=Path, help='Reviewed 82cd646a argocd directory during cutover')
    args = parser.parse_args()
    prepare(args.source, args.destination, dev=args.dev)
