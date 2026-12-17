"""Content-verified, version-pinned local/NFS Delta and artifact backup.

No source deletion or overwrite. Object-store inputs can first be materialized
with export_runtime.py; credentials belong to the existing Spark setup.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from urllib.parse import unquote, urlsplit
from uuid import uuid4


def digest(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        while block := stream.read(1024 * 1024):
            result.update(block)
    return result.hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def relative_path(value):
    if not isinstance(value, str) or chr(92) in value or urlsplit(value).scheme:
        raise ValueError('Expected a relative local file path')
    path = Path(unquote(value))
    if path.is_absolute() or not path.parts or any(p in ('..', '.') for p in path.parts):
        raise ValueError('External/parent paths are not supported')
    return path


def checked_file(root, relative):
    path = root / relative_path(relative)
    if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink() or not path.is_file():
        raise ValueError('Missing, linked or external source file: ' + str(relative))
    # Check linked directories too; never dereference an artifact/Delta escape.
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError('Symlinked source directory')
    return path


def delta_snapshot(root, version):
    root = Path(root)
    if root.is_symlink() or type(version) is not int or version < 0:
        raise ValueError('Explicit nonnegative integer Delta version required')
    active, referenced, logs = {}, set(), []
    schema = table_id = None
    for number in range(version + 1):
        relative = f'_delta_log/{number:020d}.json'
        log = checked_file(root, relative)
        logs.append(relative)
        for line in log.read_text(encoding='utf-8').splitlines():
            action = json.loads(line)
            if 'metaData' in action:
                schema, table_id = action['metaData']['schemaString'], action['metaData']['id']
            if 'remove' in action:
                active.pop(relative_path(action['remove']['path']).as_posix(), None)
            if 'add' in action:
                added = action['add']
                if added.get('deletionVector'):
                    raise ValueError('Deletion-vector tables require a standard Spark materialization')
                name = relative_path(added['path']).as_posix()
                checked_file(root, name)
                count = json.loads(added.get('stats', '{}')).get('numRecords')
                if type(count) is not int or count < 0:
                    raise ValueError('Delta row statistics required for snapshot verification')
                referenced.add(name)
                active[name] = count
    if schema is None or not table_id:
        raise ValueError('Delta schema/table ID is missing')
    return {'version': version, 'rows': sum(active.values()), 'table_id': table_id,
            'schema': schema, 'active_files': sorted(active),
            'files': sorted(set(logs) | referenced)}


def inventory(root, relatives=None):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError('A local directory without symlinks is required')
    if relatives is None:
        paths = list(root.rglob('*'))
        if any(p.is_symlink() for p in paths):
            raise ValueError('Symlinks are not backed up')
        relatives = [p.relative_to(root).as_posix() for p in paths if p.is_file()]
        forbidden = ('.env', '.jceks', '.pem', '.key')
        if any(Path(p).name.startswith('.env') or Path(p).suffix.lower() in forbidden
               or '.credentials' in Path(p).parts for p in relatives):
            raise ValueError('Artifact directory contains deployment secret files')
    return {str(relative): {'bytes': checked_file(root, str(relative)).stat().st_size,
                            'sha256': digest(checked_file(root, str(relative)))}
            for relative in sorted(relatives)}


def resource_manifest(resource):
    name = resource['name']
    if not isinstance(name, str) or not name or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for c in name):
        raise ValueError('Use a simple lowercase resource name')
    original = Path(resource['path'])
    if original.is_symlink():
        raise ValueError('Source root must not be a symlink')
    source = original.resolve()
    if resource['kind'] == 'delta':
        snapshot = delta_snapshot(source, resource['version'])
        files = inventory(source, snapshot['files'])
    elif resource['kind'] == 'artifacts':
        if resource.get('immutable') is not True:
            raise ValueError('Freeze the MLflow artifact export before backing it up')
        snapshot = None
        files = inventory(source)
        if not files:
            raise ValueError('An empty artifact directory is not proof of model backup')
    else:
        raise ValueError('Unknown backup resource kind')
    return {'name': name, 'kind': resource['kind'], 'source': str(source), 'snapshot': snapshot,
            'files': files, 'fixture_only': resource.get('fixture_only', False),
            'origin': resource.get('origin'), 'role': resource.get('role')}


def validate_contents(directory, manifest):
    for resource in manifest['resources']:
        folder = directory / 'resources' / resource['name']
        actual = inventory(folder)
        if actual != resource['files']:
            raise ValueError('Backup/restore file checksums differ: ' + resource['name'])
        if resource['kind'] == 'delta':
            snapshot = delta_snapshot(folder, resource['snapshot']['version'])
            if snapshot != resource['snapshot']:
                raise ValueError('Restored Delta version/schema/rows differ')


def read_manifest(directory):
    value = json.loads(checked_file(Path(directory), 'manifest.json').read_text(encoding='utf-8'))
    seal = value.pop('manifest_sha256')
    if hashlib.sha256(canonical(value)).hexdigest() != seal:
        raise ValueError('Backup manifest checksum differs')
    if value.get('format_version') != 1:
        raise ValueError('Unsupported backup manifest version')
    names = [r['name'] for r in value['resources']]
    if len(set(names)) != len(names):
        raise ValueError('Duplicate resource names')
    for name in names:
        if relative_path(name).parts != (name,):
            raise ValueError('Invalid resource path')
    value['manifest_sha256'] = seal
    return value


def local_directory(value, *, must_exist):
    if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
        raise ValueError('A nonempty local/NFS directory path is required')
    value = os.fspath(value)
    scheme = urlsplit(value).scheme
    if '://' in value or (scheme and not (len(scheme) == 1 and len(value) > 1 and value[1] == ':')):
        raise ValueError('Materialize object-store inputs before local backup')
    original = Path(value).absolute()
    for part in (original, *original.parents):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise ValueError('Linked/junction directory paths are not supported')
        if part.exists() and not part.is_dir():
            raise ValueError('A path component is not a directory: ' + str(part))
    if must_exist and not original.is_dir():
        raise ValueError('Input directory does not exist: ' + str(original))
    return original.resolve()


def _space_policy(plan):
    policy = plan.get('preflight', {})
    if not isinstance(policy, dict) or set(policy) - {'reserve_bytes', 'headroom_percent'}:
        raise ValueError('Unsupported preflight settings')
    result = {'reserve_bytes': policy.get('reserve_bytes', 64 * 1024 * 1024),
              'headroom_percent': policy.get('headroom_percent', 10)}
    if any(type(v) is not int or v < 0 for v in result.values()):
        raise ValueError('Space reserve and headroom must be nonnegative integers')
    return result


def _backup_preflight(plan, backup_root):
    if not isinstance(plan, dict) or not isinstance(plan.get('resources'), list) or not plan['resources']:
        raise ValueError('Nonempty backup resource list required')
    policy = _space_policy(plan)
    backup_root = local_directory(backup_root, must_exist=False)
    names = []
    for resource in plan['resources']:
        if not isinstance(resource, dict):
            raise ValueError('Each resource must be an object')
        name = resource.get('name')
        if not isinstance(name, str) or not name or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for c in name):
            raise ValueError('Use a simple lowercase resource name')
        names.append(name)
        source = local_directory(resource.get('path'), must_exist=True)
        if backup_root == source or backup_root.is_relative_to(source) or source.is_relative_to(backup_root):
            raise ValueError('Backup output and input directories must not overlap')
        if resource.get('kind') == 'delta':
            version = resource.get('version')
            if type(version) is not int or version < 0:
                raise ValueError('Explicit nonnegative integer Delta version required: ' + name)
        elif resource.get('kind') != 'artifacts':
            raise ValueError('Unknown backup resource kind')
    if len(set(names)) != len(names):
        raise ValueError('Unique backup resource names required')
    resources = [resource_manifest(r) for r in plan['resources']]
    if not resources or len({r['name'] for r in resources}) != len(resources):
        raise ValueError('Nonempty unique backup resource list required')
    identity = {'format_version': 1, 'resources': resources, 'scope': plan.get('scope', 'explicit-plan')}
    snapshot_id = hashlib.sha256(canonical(identity)).hexdigest()
    manifest = {**identity, 'snapshot_id': snapshot_id}
    manifest['manifest_sha256'] = hashlib.sha256(canonical(manifest)).hexdigest()
    target = backup_root / snapshot_id
    if target.is_symlink() or (hasattr(target, 'is_junction') and target.is_junction()):
        raise ValueError('Existing backup target must not be linked')
    repeated = target.exists()
    if target.exists():
        if read_manifest(target) != manifest:
            raise ValueError('Existing backup differs; refusing overwrite')
        validate_contents(target, manifest)
    ancestor = backup_root
    while not ancestor.exists():
        ancestor = ancestor.parent
    payload_bytes = sum(f['bytes'] for r in resources for f in r['files'].values())
    manifest_bytes = len(json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8'))
    copy_bytes = 0 if repeated else payload_bytes + manifest_bytes
    headroom_bytes = (copy_bytes * policy['headroom_percent'] + 99) // 100
    required_bytes = 0 if repeated else copy_bytes + headroom_bytes + policy['reserve_bytes']
    free_bytes = shutil.disk_usage(ancestor).free
    if free_bytes < required_bytes:
        raise OSError(f'Insufficient free space: required={required_bytes}, free={free_bytes}, path={ancestor}')
    # Test actual write permission rather than trusting os.access/admin permission bits.
    # A dry run leaves no output directories or staging files; the probe is removed.
    if not repeated:
        with tempfile.TemporaryFile(dir=ancestor) as probe:
            probe.write(b'backup-preflight')
            probe.flush()
    report = {'status': 'passed', 'output': str(backup_root), 'probe_directory': str(ancestor),
              'snapshot_id': snapshot_id, 'idempotent_repeat': repeated,
              'payload_bytes': payload_bytes, 'manifest_bytes': manifest_bytes,
              'headroom_bytes': headroom_bytes, 'reserve_bytes': policy['reserve_bytes'],
              'required_free_bytes': required_bytes, 'observed_free_bytes': free_bytes,
              'space_policy': policy,
              'resources': [{'name': r['name'], 'kind': r['kind'],
                             'version': r['snapshot']['version'] if r['snapshot'] else None,
                             'rows': r['snapshot']['rows'] if r['snapshot'] else None,
                             'files': len(r['files'])} for r in resources]}
    return backup_root, target, manifest, report


def preflight_backup(plan, backup_root):
    """Validate inputs/output and current space; do not create a backup directory."""
    return _backup_preflight(plan, backup_root)[3]


def create_backup(plan, backup_root):
    backup_root, target, manifest, report = _backup_preflight(plan, backup_root)
    if report['idempotent_repeat']:
        return target, manifest, True
    resources = manifest['resources']
    backup_root.mkdir(parents=True, exist_ok=True)
    temporary = backup_root / ('.staging-' + uuid4().hex)
    temporary.mkdir()
    for resource in resources:
        source = Path(resource['source'])
        for relative in resource['files']:
            path = temporary / 'resources' / resource['name'] / relative_path(relative)
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(checked_file(source, relative), path)
        after = inventory(source) if resource['kind'] == 'artifacts' else inventory(source, resource['files'])
        if after != resource['files']:
            raise ValueError('Source changed during backup; staging not activated')
    (temporary / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    validate_contents(temporary, manifest)
    if target.exists():
        raise FileExistsError('Concurrent target appeared; retry after verifying it')
    os.rename(temporary, target)
    return target, manifest, False


def restore_backup(backup, destination):
    backup, destination = Path(backup).resolve(), Path(destination).resolve()
    manifest = read_manifest(backup)
    validate_contents(backup, manifest)
    if destination == backup or destination.is_relative_to(backup):
        raise ValueError('Restore must be a separate directory')
    for resource in manifest['resources']:
        source = Path(resource['source'])
        if destination == source or destination.is_relative_to(source) or source.is_relative_to(destination):
            raise ValueError('Restore must not overlap an original source')
    if destination.exists():
        if read_manifest(destination) != manifest:
            raise ValueError('Existing restore differs; refusing overwrite')
        validate_contents(destination, manifest)
        return manifest, True
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / ('.restore-' + uuid4().hex)
    temporary.mkdir()
    for resource in manifest['resources']:
        shutil.copytree(backup / 'resources' / resource['name'],
                        temporary / 'resources' / resource['name'])
    (temporary / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    validate_contents(temporary, manifest)
    if destination.exists():
        raise FileExistsError('Restore target appeared during copying')
    os.rename(temporary, destination)
    return manifest, False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_subparsers(dest='command', required=True)
    backup = command.add_parser('backup');backup.add_argument('--plan', type=Path, required=True);backup.add_argument('--output', type=Path, required=True)
    preflight = command.add_parser('preflight');preflight.add_argument('--plan', type=Path, required=True);preflight.add_argument('--output', type=Path, required=True)
    restore = command.add_parser('restore');restore.add_argument('--backup', type=Path, required=True);restore.add_argument('--output', type=Path, required=True)
    check = command.add_parser('verify');check.add_argument('--backup', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'preflight':
        print(json.dumps(preflight_backup(json.loads(args.plan.read_text(encoding='utf-8')), args.output), ensure_ascii=False))
        return
    if args.command == 'backup':
        path, manifest, repeated = create_backup(json.loads(args.plan.read_text(encoding='utf-8')), args.output)
    elif args.command == 'restore':
        manifest, repeated = restore_backup(args.backup, args.output);path = args.output
    else:
        manifest = read_manifest(args.backup);validate_contents(args.backup, manifest);path = args.backup;repeated = False
    print(json.dumps({'path': str(path), 'snapshot_id': manifest['snapshot_id'], 'idempotent_repeat': repeated,
                      'resources': len(manifest['resources'])}, ensure_ascii=False))


if __name__ == '__main__':
    main()
