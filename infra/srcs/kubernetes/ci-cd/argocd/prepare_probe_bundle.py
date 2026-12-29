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
PROBES = ('activity_probe.py', 'stream_probe.py', 'service_probe.py')


def render(original):
    if hashlib.sha256(original.encode()).hexdigest() != REVIEWED or original.count(MARK) != 1:
        raise ValueError('unreviewed SSH dispatcher')
    return original.replace(MARK, FILES + MARK)


def prepare(source, destination):
    content = {'dispatch.py': render(source.read_text(encoding='utf8'))}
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
    args = parser.parse_args()
    prepare(args.source, args.destination)
