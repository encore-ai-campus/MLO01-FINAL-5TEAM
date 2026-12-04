"""Copy an inactive local/NFS Delta table while preserving every retained version.

No source deletion, renaming, Delta rewrite, or checkpoint changes are performed.
Fail closed for pruned logs, external files, deletion vectors, or changing input.
"""
import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from session_feature_tables import GOLD_TABLE, LEGACY_TABLE, pinned_versions


def sha256(path):
    value = hashlib.sha256()
    with path.open('rb') as source:
        while block := source.read(1024 * 1024):
            value.update(block)
    return value.hexdigest()


def files_manifest(root):
    result = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('Symlinks are not supported in Delta migration')
        if path.is_file():
            result[path.relative_to(root).as_posix()] = {
                'bytes': path.stat().st_size, 'sha256': sha256(path)}
    return result


def snapshots(root):
    logs = sorted((root / '_delta_log').glob('*.json'))
    if not logs or [int(p.stem) for p in logs] != list(range(int(logs[-1].stem) + 1)):
        raise ValueError('Full contiguous Delta JSON history from version 0 is required; '
                         'use a checkpoint-aware migration for pruned tables')
    active, schema, table_id, result = {}, None, None, []
    for log in logs:
        for line in log.read_text(encoding='utf-8').splitlines():
            action = json.loads(line)
            if 'metaData' in action:
                schema, table_id = action['metaData']['schemaString'], action['metaData']['id']
            if 'remove' in action:
                active.pop(action['remove']['path'], None)
            if 'add' in action:
                add = action['add']; name = unquote(add['path'])
                if (urlsplit(name).scheme or name.startswith('/') or
                        '..' in Path(name).parts or add.get('deletionVector')):
                    raise ValueError('External paths or deletion vectors need a specialized migration')
                if not (root / name).is_file():
                    raise ValueError(f'Retained version file is missing: {name}')
                count = json.loads(add.get('stats', '{}')).get('numRecords')
                if type(count) is not int or count < 0:
                    raise ValueError('Per-file row statistics required for version comparison')
                active[add['path']] = count
        if schema is None:
            raise ValueError('Missing Delta schema metadata')
        result.append({'version': int(log.stem), 'rows': sum(active.values()),
                       'schema': schema, 'table_id': table_id, 'active_files': dict(active)})
    return result


def migrate(source, destination, *, writers_stopped=False):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if not writers_stopped:
        raise ValueError('Stop all source and target writers before migration')
    if source.name != LEGACY_TABLE or destination.name != GOLD_TABLE:
        raise ValueError('Expected feature_history -> gold_session_feature paths')
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError('Source and target paths must not overlap')
    before = files_manifest(source); versions = snapshots(source)
    if destination.exists():
        if files_manifest(destination) != before or snapshots(destination) != versions:
            raise ValueError('Existing target differs; refusing overwrite')
        return {'already_migrated': True, 'source': str(source), 'destination': str(destination),
                'source_unchanged': True, 'versions': versions,
                'delta_versions': pinned_versions(versions[-1]['version']), 'files': before}
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / (destination.name + '.copy-' + uuid4().hex)
    shutil.copytree(source, temporary)
    if (files_manifest(source) != before or files_manifest(temporary) != before or
            snapshots(temporary) != versions):
        raise ValueError('Source changed or copy differs; original retained, temporary copy not activated')
    # These are our new paths only. Never replace an existing table or move the source.
    if destination.exists():
        raise ValueError('Target appeared while copying; refusing overwrite')
    os.rename(temporary, destination)
    return {'already_migrated': False, 'source': str(source), 'destination': str(destination),
            'source_unchanged': True, 'versions': versions,
            'delta_versions': pinned_versions(versions[-1]['version']), 'files': before}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--writers-stopped', action='store_true')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    result = migrate(args.source, args.destination, writers_stopped=args.writers_stopped)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k not in {'files', 'versions'}}, ensure_ascii=False))


if __name__ == '__main__':
    main()
