"""Prepare a separate SSH dispatcher for offline review. Never execute or install it."""
import argparse
import hashlib
import os
from pathlib import Path


# The 12-character SHA-256 prefix recorded in 11-107 detects version drift.
# It is not an authenticity check. Review the trusted original and resulting diff.
REVIEWED = '5347b80cb57a'
START = 'def reads(q):\n'
OLD = """    if not f and k in ('pods','jobs'):
        rows=get(k)['items']
        if k=='jobs':return json.dumps(dict(items=list(map(job,rows))))
        return json.dumps(dict(items=[dict(metadata=meta(i),status=keep(i['status'],'phase')) for i in rows]))
"""
NEW = """    if (not f and k in ('pods','jobs')) or k.startswith('validatingadmission'):
        return json.dumps(LockInventory(get).read(q))
"""


def render(original):
    digest = hashlib.sha256(original.encode('utf8')).hexdigest()
    if not digest.startswith(REVIEWED) or original.count(START) != 1 or 'LockInventory' in original:
        raise ValueError('unexpected SSH dispatcher version')
    prefix, _, reads = original.partition(START)
    if reads.count(OLD) != 1 or OLD not in reads.split('\ndef ', 1)[0]:
        raise ValueError('unexpected SSH read branch')
    helper = Path(__file__).with_name('lock_reads.py').read_text(encoding='utf8')
    result = prefix + helper.rstrip() + '\n\n\n' + START + reads.replace(OLD, NEW, 1)
    compile(result, 'dispatch.py', 'exec')
    return result


def prepare(source, destination):
    if source.is_symlink() or not source.is_file():
        raise ValueError('expected a local dispatcher copy')
    result = render(source.read_text(encoding='utf8'))
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w', encoding='utf8', newline='\n') as output:
        output.write(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='reviewed local copy of dispatch.py')
    parser.add_argument('destination', type=Path, help='new file for review')
    args = parser.parse_args()
    prepare(args.source, args.destination)


if __name__ == '__main__':
    main()
